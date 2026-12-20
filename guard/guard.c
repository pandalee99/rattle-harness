/*
 * rt-guard supervises exactly one invocation. It reports process facts, never
 * test success. A separate process per invocation lets us subreap even children
 * that create a new session, without confusing them with a concurrent test.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/signalfd.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static const char usage[] =
    "Usage: rt-guard TIMEOUT_MS GRACE_MS MEMORY_MIB LIMIT_BYTES -- PROGRAM [ARG...]\n"
    "  TIMEOUT_MS   1..86400000, measured with CLOCK_MONOTONIC\n"
    "  GRACE_MS     0..10000 between TERM and KILL\n"
    "  MEMORY_MIB   0..1048576 per process, 0 inherits the address-space limit\n"
    "  LIMIT_BYTES  1..16777216 per stream, keeping the head and tail\n"
    "  PROGRAM      executable path, no PATH or shell lookup\n";

struct stream {
    int fd;
    size_t limit;
    uint64_t total;
    unsigned char *bytes;
};

struct guard {
    uint64_t started, timeout, grace; /* microseconds */
    pid_t leader;
    int signals;
    int children;
    struct stream out, err;
    const char *kind;
    int code;
};

static uint64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000 + (uint64_t)t.tv_nsec / 1000;
}

static int number(const char *p, int maximum) {
    int n = 0;
    if (!*p) return -1;
    for (; *p; ++p) {
        if (*p < '0' || *p > '9' || n > (maximum - (*p - '0')) / 10) return -1;
        n = n * 10 + (*p - '0');
    }
    return n;
}

/* The first floor(limit/2) bytes never change. The rest form a ring. */
static void retain(struct stream *s, const unsigned char *data, size_t n) {
    const size_t head = s->limit / 2, tail = s->limit - head;
    if (s->total < head) {
        size_t first = head - s->total;
        if (first > n) first = n;
        memcpy(s->bytes + s->total, data, first);
        s->total += first;
        data += first;
        n -= first;
    }
    if (n > tail) {
        s->total += n - tail;
        data += n - tail;
        n = tail;
    }
    while (n) {
        size_t at = head + (s->total - head) % tail;
        size_t count = s->limit - at < n ? s->limit - at : n;
        memcpy(s->bytes + at, data, count);
        s->total += count;
        data += count;
        n -= count;
    }
}

/* Limit each turn so an infinite writer cannot starve a deadline or the other stream. */
static int drain(struct stream *s) {
    unsigned char buf[16384];
    for (int i = 0; s->fd >= 0 && i < 16; ++i) {
        ssize_t n = read(s->fd, buf, sizeof buf);
        if (n > 0) retain(s, buf, (size_t)n);
        else if (n == 0) {
            close(s->fd);
            s->fd = -1;
        } else if (errno == EAGAIN) break;
        else if (errno != EINTR) return errno;
    }
    return 0;
}

static int send_bytes(const void *data, size_t n) {
    const unsigned char *bytes = data;
    while (n) {
        /* Never block forever if the consumer stopped draining the result. */
        struct pollfd output = {STDOUT_FILENO, POLLOUT, 0};
        int ready = poll(&output, 1, 10000);
        if (!ready) return ETIMEDOUT;
        if (ready < 0) return errno;
        ssize_t wrote = write(STDOUT_FILENO, bytes, n < PIPE_BUF ? n : PIPE_BUF);
        if (wrote < 0) return errno;
        if (!wrote) return EIO;
        bytes += wrote;
        n -= (size_t)wrote;
    }
    return 0;
}

static int send_stream(const struct stream *s) {
    if (s->total <= s->limit) return send_bytes(s->bytes, (size_t)s->total);
    size_t head = s->limit / 2, at = head + (s->total - head) % (s->limit - head);
    int e = send_bytes(s->bytes, head);
    if (!e) e = send_bytes(s->bytes + at, s->limit - at);
    if (!e) e = send_bytes(s->bytes + head, at - head);
    return e;
}

static int report(struct guard *g, int error) {
    struct rusage stats = {0};
    if (getrusage(RUSAGE_CHILDREN, &stats) && !error) error = errno;
    char header[256];
    int n = snprintf(header, sizeof header,
        "RHG1 %s %d %" PRIu64 " %ld %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
        error ? "infra" : g->kind, error ? error : g->code, now() - g->started,
        stats.ru_maxrss, g->out.total, g->err.total,
        g->out.total < g->out.limit ? g->out.total : (uint64_t)g->out.limit,
        g->err.total < g->err.limit ? g->err.total : (uint64_t)g->err.limit);
    if (n < 0 || n >= (int)sizeof header) return EOVERFLOW;
    int e = send_bytes(header, (size_t)n);
    if (!e) e = send_stream(&g->out);
    if (!e) e = send_stream(&g->err);
    return e;
}

/* Drop launcher FDs in the guard too: holding a stray pipe writer there
 * would still block the reader until this entire invocation finished. */
static int close_extra(int first) {
#ifdef SYS_close_range
    if (syscall(SYS_close_range, (unsigned int)first, UINT_MAX, 0U) == 0) return 0;
#endif
    DIR *dir = opendir("/proc/self/fd");
    if (!dir) return -1;
    struct dirent *ent;
    for (;;) {
        errno = 0;
        ent = readdir(dir);
        if (!ent) break;
        int fd = number(ent->d_name, INT_MAX);
        if (fd >= first && fd != dirfd(dir)) close(fd);
    }
    int e = errno;
    closedir(dir);
    errno = e;
    return e ? -1 : 0;
}

static _Noreturn void launch(pid_t parent, int input, int pipes[3][2], int memory,
                             char **command) {
    int channel = pipes[2][1];
    if (prctl(PR_SET_PDEATHSIG, SIGKILL)) goto fail;
    if (getppid() != parent) _exit(126);
    if (setsid() < 0 || dup2(input, 0) < 0 || dup2(pipes[0][1], 1) < 0 ||
        dup2(pipes[1][1], 2) < 0 || dup3(channel, 3, O_CLOEXEC) < 0) goto fail;
    channel = 3; /* CLOEXEC: distinguish setup errors from an actual exit(127). */
    if (close_extra(4) || setrlimit(RLIMIT_CORE, &(struct rlimit){0, 0})) goto fail;
    if (memory) {
        struct rlimit r;
        if (getrlimit(RLIMIT_AS, &r)) goto fail;
        rlim_t cap = (rlim_t)memory * 1024 * 1024;
        if (r.rlim_cur < cap) cap = r.rlim_cur;
        if (setrlimit(RLIMIT_AS, &(struct rlimit){cap, cap})) goto fail;
    }
    for (int sig = 1; sig < NSIG; ++sig) {
        if (sig != SIGKILL && sig != SIGSTOP &&
            signal(sig, SIG_DFL) == SIG_ERR && errno != EINVAL) goto fail;
    }
    sigset_t empty;
    sigemptyset(&empty);
    if (sigprocmask(SIG_SETMASK, &empty, NULL)) goto fail;
    execv(command[0], command);
fail: {
        int e = errno;
        ssize_t n;
        do n = write(channel, &e, sizeof e); while (n < 0 && errno == EINTR);
        _exit(127);
    }
}

static int controls(struct guard *g, pid_t parent) {
    const int watched[] = {SIGCHLD, SIGINT, SIGTERM, SIGHUP, SIGQUIT, SIGALRM,
                           SIGUSR1, SIGUSR2, SIGXCPU, SIGXFSZ};
    sigset_t mask;
    sigemptyset(&mask);
    for (size_t i = 0; i < sizeof watched / sizeof *watched; ++i)
        sigaddset(&mask, watched[i]);
    if (sigprocmask(SIG_SETMASK, &mask, NULL)) return errno;
    for (size_t i = 0; i < sizeof watched / sizeof *watched; ++i)
        if (signal(watched[i], SIG_DFL) == SIG_ERR) return errno;
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR ||
        prctl(PR_SET_CHILD_SUBREAPER, 1) || prctl(PR_SET_PDEATHSIG, SIGTERM)) return errno;
    /* Queue the same notification for a death just before prctl. */
    if (getppid() != parent && kill(getpid(), SIGTERM)) return errno;
    g->signals = signalfd(-1, &mask, SFD_CLOEXEC | SFD_NONBLOCK);
    if (g->signals < 0) return errno;
    g->children = open("/proc/thread-self/children", O_RDONLY | O_CLOEXEC);
    return g->children < 0 ? errno : 0;
}

static int read_control(int fd, int *stop) {
    struct signalfd_siginfo events[16];
    ssize_t n = read(fd, events, sizeof events);
    if (n < 0) return errno == EAGAIN ? 0 : errno;
    for (size_t i = 0; i < (size_t)n / sizeof *events; ++i)
        if (!*stop && events[i].ssi_signo != SIGCHLD) *stop = (int)events[i].ssi_signo;
    return 0;
}

static int signal_group(pid_t pid, int sig) {
    if (kill(-pid, sig) == 0) return 0;
    if (errno != ESRCH) return errno;
    /* A deadline or signal may arrive before the child reaches setsid(). */
    return kill(pid, sig) == 0 || errno == ESRCH ? 0 : errno;
}

static int monitor(struct guard *g) {
    uint64_t deadline = g->started + g->timeout;
    for (;;) {
        int stop = 0;
        int e = read_control(g->signals, &stop);
        if (!e) e = drain(&g->out);
        if (!e) e = drain(&g->err);
        if (e) return e;

        /* Reap adopted zombies while the leader runs. Retain the leader's
         * PID until the final group signal, even if it already exited. */
        siginfo_t info = {0};
        for (int i = 0; i < 64; ++i) {
            if (waitid(P_ALL, 0, &info, WEXITED | WNOHANG | WNOWAIT)) return errno;
            if (!info.si_pid || info.si_pid == g->leader) break;
            if (waitpid(info.si_pid, NULL, WNOHANG) < 0) return errno;
        }
        uint64_t t = now();
        /* The deadline is for observed completion. If the supervisor was
         * descheduled, a finished leader is not evidence it finished in time. */
        if (stop || t >= deadline) {
            if (g->kind) return 0; /* grace elapsed or a second signal */
            g->kind = stop ? "cancel" : "timeout";
            g->code = stop;
            if (!g->grace || info.si_pid == g->leader) return 0;
            deadline = t + g->grace;
            e = signal_group(g->leader, SIGTERM);
            if (e) return e;
        }
        if (info.si_pid == g->leader) return 0;
        if (info.si_pid) continue; /* more adopted zombies may be waiting */
        /* The result pipe is a second link to the caller. Only errors or a
         * hangup matter here. Polling for POLLOUT would turn this into a spin. */
        struct pollfd ready[] = {
            {g->signals, POLLIN, 0}, {g->out.fd, POLLIN, 0}, {g->err.fd, POLLIN, 0},
            {STDOUT_FILENO, 0, 0}
        };
        int ms = (int)((deadline - t + 999) / 1000);
        if (poll(ready, 4, ms) < 0 && errno != EINTR) return errno;
        if (ready[3].revents) return EPIPE;
    }
}

/* Only read our own direct children. They cannot be reaped (and their PIDs
 * reused) until this single thread returns to waitpid. Repeat after each wave
 * of adoption, including for processes which double-forked or called setsid. */
static int kill_adopted(int children) {
    char pids[16384];
    ssize_t n = pread(children, pids, sizeof pids - 1, 0);
    if (n < 0) return errno;
    pids[n] = '\0';
    for (char *p = pids; *p;) {
        char *end = strchr(p, ' ');
        if (!end) break; /* never signal a possibly truncated PID */
        *end = '\0';
        int pid = number(p, INT_MAX);
        if (pid <= 1) return EPROTO;
        if (kill((pid_t)pid, SIGKILL) && errno != ESRCH) return errno;
        p = end + 1;
    }
    return 0;
}

static int cleanup(struct guard *g) {
    uint64_t deadline = now() + 2000000;
    int error = signal_group(g->leader, SIGKILL);
    int waited = 0;
    while (now() < deadline) {
        int status;
        pid_t child = waitpid(-1, &status, WNOHANG);
        if (child == g->leader) {
            waited = 1;
            if (!g->kind) {
                g->kind = WIFEXITED(status) ? "exit" : "signal";
                g->code = WIFEXITED(status) ? WEXITSTATUS(status) : WTERMSIG(status);
            }
        }
        if (child > 0) continue;
        if (child < 0) {
            if (errno == EINTR) continue;
            if (errno != ECHILD || !waited) return errno;
            /* Read through EOF only after all potential writers have died. */
            while (g->out.fd >= 0 || g->err.fd >= 0) {
                if (now() >= deadline) return EBUSY;
                int e = drain(&g->out);
                if (!e) e = drain(&g->err);
                if (e) return e;
            }
            return error;
        }
        int ignored = 0;
        int e = kill_adopted(g->children);
        if (!e) e = read_control(g->signals, &ignored);
        if (e && !error) error = e;
        struct pollfd event = {g->signals, POLLIN, 0};
        poll(&event, 1, 2);
    }
    return error ? error : ETIMEDOUT;
}

static int run(struct guard *g, pid_t parent, int memory, char **command) {
    if (close_extra(3)) return errno;
    int e = controls(g, parent);
    if (e) return e;
    /* An exec in a shell with background jobs could otherwise make those
     * jobs look like descendants of this invocation during cleanup. */
    siginfo_t existing = {0};
    if (!waitid(P_ALL, 0, &existing, WEXITED | WNOHANG | WNOWAIT)) return EBUSY;
    if (errno != ECHILD) return errno;
    int input = open("/dev/null", O_RDONLY);
    if (input < 0) return errno;
    int pipes[3][2];
    for (int i = 0; i < 3; ++i) {
        if (pipe2(pipes[i], O_CLOEXEC) < 0 || fcntl(pipes[i][0], F_SETFL, O_NONBLOCK) < 0)
            return errno;
    }
    int stop = 0;
    e = read_control(g->signals, &stop);
    if (e) return e;
    if (stop || now() >= g->started + g->timeout) {
        g->kind = stop ? "cancel" : "timeout";
        g->code = stop;
        return 0;
    }
    /* Already reparented before main? PDEATHSIG would watch the new parent.
     * A closed result pipe still tells us that our caller is gone. */
    struct pollfd receiver = {STDOUT_FILENO, 0, 0};
    if (poll(&receiver, 1, 0) < 0) return errno;
    if (receiver.revents) return EPIPE;
    pid_t self = getpid();
    g->leader = fork();
    if (g->leader < 0) return errno;
    if (!g->leader) launch(self, input, pipes, memory, command);
    close(input);
    for (int i = 0; i < 3; ++i) close(pipes[i][1]);
    g->out.fd = pipes[0][0];
    g->err.fd = pipes[1][0];
    e = monitor(g);
    int reaped = cleanup(g);
    if (reaped) return reaped;
    if (e) return e;

    int failure;
    ssize_t n = read(pipes[2][0], &failure, sizeof failure);
    if (n < 0) return errno;
    if (n == 0) return 0;
    return n == sizeof failure && failure > 0 ? failure : EPROTO;
}

int main(int argc, char **argv) {
    pid_t parent = getppid();
    if (argc == 2 && !strcmp(argv[1], "--help")) {
        fputs(usage, stdout);
        return 0;
    }
    if (argc < 7 || strcmp(argv[5], "--") || !*argv[6]) goto invalid;
    int timeout = number(argv[1], 86400000), grace = number(argv[2], 10000);
    int memory = number(argv[3], 1048576), limit = number(argv[4], 16777216);
    if (timeout < 1 || grace < 0 || memory < 0 || limit < 1) goto invalid;
    int mode = fcntl(STDOUT_FILENO, F_GETFL);
    if (mode < 0 || (mode & O_ACCMODE) == O_RDONLY) {
        fputs("rt-guard: stdout is unavailable for RHG1\n", stderr);
        return 1;
    }
    struct guard g = {
        .started = now(), .timeout = (uint64_t)timeout * 1000,
        .grace = (uint64_t)grace * 1000,
        .out = {.limit = (size_t)limit, .bytes = malloc((size_t)limit)},
        .err = {.limit = (size_t)limit, .bytes = malloc((size_t)limit)},
    };
    int error = g.out.bytes && g.err.bytes ? run(&g, parent, memory, argv + 6) : ENOMEM;
    int sent = report(&g, error);
    free(g.out.bytes);
    free(g.err.bytes);
    if (!sent) return 0;
    fprintf(stderr, "rt-guard: cannot write RHG1: %s\n", strerror(sent));
    return 1;
invalid:
    fputs(usage, stderr);
    return 2;
}
