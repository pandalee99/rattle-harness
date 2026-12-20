/* Linux benchmark observer. Fork the workload from a small address space.
 * A Python parent can contribute its entire resident set to the child's
 * pre-exec high-water mark, even when launching /usr/bin/true. */
#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static long long micros(struct timeval t) {
    return (long long)t.tv_sec * 1000000 + t.tv_usec;
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    char *end;
    errno = 0;
    long fd = strtol(argv[1], &end, 10);
    if (errno || *end || fd < 3 || fd > INT_MAX) return 2;
    struct timespec begin, finish;
    if (clock_gettime(CLOCK_MONOTONIC, &begin)) return 3;
    pid_t pid = fork();
    if (pid < 0) return 3;
    if (pid == 0) {
        if (close((int)fd)) _exit(126);
        execvp(argv[2], argv + 2);
        perror("execvp");
        _exit(127);
    }
    /* On a driver's timeout the entire group receives SIGTERM. Keep
     * waiting so an ordinary workload is reaped before the observer exits. */
    if (signal(SIGTERM, SIG_IGN) == SIG_ERR) return 3;
    struct rusage usage;
    int status;
    while (wait4(pid, &status, 0, &usage) < 0) {
        if (errno != EINTR) return 3;
    }
    if (clock_gettime(CLOCK_MONOTONIC, &finish)) return 3;
    long long elapsed = (long long)(finish.tv_sec - begin.tv_sec) * 1000000000
                      + finish.tv_nsec - begin.tv_nsec;
    int n = dprintf((int)fd, "%d %lld %lld %lld %ld\n", status, elapsed,
                    micros(usage.ru_utime), micros(usage.ru_stime), usage.ru_maxrss);
    return n > 0 && close((int)fd) == 0 ? 0 : 3;
}
