/* A deliberately small adversarial protocol peer for Linux integration tests.
 * Rattle examples separately exercise actual compiler output and proofs.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static const char *request;
static const char *get(const char *key) {
    const char *value = getenv(key);
    if (!value) {
        fprintf(stderr, "missing %s\n", key);
        exit(99);
    }
    return value;
}

static bool is(const char *name) {
    return strcmp(request, name) == 0;
}

static void log_start(const char *key) {
    const char *file = getenv("FIXTURE_LOG");
    if (!file) return;
    int fd = open(file, O_WRONLY | O_APPEND | O_CREAT, 0600);
    if (fd < 0 || dprintf(fd, "%s %ld\n", key, (long)getpid()) < 0 || close(fd) != 0)
        exit(97);
}

static int crash(int sig, const char *message) {
    if (message) fputs(message, stderr);
    fflush(stderr);
    if (raise(sig) != 0) return 98;
    return 96; /* signal unexpectedly caught or ignored */
}

static void pause_ms(long ms) {
    struct timespec delay = {.tv_sec = ms / 1000, .tv_nsec = (ms % 1000) * 1000000};
    while (nanosleep(&delay, &delay) < 0 && errno == EINTR) {}
}

int main(int argc, char **argv) {
    if (argc != 2 || strlen(argv[1]) != 16 || strcmp(get("RT_TEST_ID"), argv[1]))
        return 95;
    const char *full = get("RT_TEST_NAME");
    const char *tail = strrchr(full, ':');
    request = tail ? tail + 1 : full;
    bool io = strstr(strrchr(argv[0], '/') ? strrchr(argv[0], '/') : argv[0], "peer-io") != NULL;
    log_start(request);
    if (is("io") || is("slowio") || is("iofail")) {
        if (is("slowio")) pause_ms(150);
        if (!io) return 52;
        printf("receipt: %s\n", argv[1]);
        if (is("iofail") && !strcmp(get("RT_TEST_ATTEMPT"), "1")) return 51;
        return 50;
    }
    if (is("unknown")) return 52;
    if (io) return 94;
    if (is("zero")) return 0;
    if (is("manual124")) return 124;
    if (is("manual132")) return 132;
    if (is("manual133")) return 133;
    if (is("fail") || is("fail2")) return 51;
    if (is("toggle")) return getenv("FIXTURE_FIXED") ? 50 : 51;
    if (is("flaky")) {
        fprintf(stderr, "attempt %s\n", get("RT_TEST_ATTEMPT"));
        return strcmp(get("RT_TEST_ATTEMPT"), "1") ? 50 : 51;
    }
    if (is("panic")) return crash(SIGILL, "panicked at src/lib.rt:37:9:\ninvalid total\n");
    if (is("silent")) return crash(SIGILL, NULL);
    if (is("wrong")) return crash(SIGILL, "expected\npanicked: different\n");
    if (is("assertion")) return crash(SIGILL, "panicked: assertion failed: x < limit\n");
    if (is("trap")) return crash(SIGTRAP, NULL);
    if (is("segv")) return crash(SIGSEGV, "panicked: not a panic\n");
    if (is("binary")) {
        const unsigned char invalid[] = {0, 0xff, 0x1b, '[', '2', 'J', '&', '<', '>', ']'};
        fwrite(invalid, 1, sizeof(invalid), stdout);
        fprintf(stderr, "stderr of <&>\n");
        return 51;
    }
    if (is("flood")) {
        fputs("panicked: head", stderr);
        for (size_t i = 0; i < 512; ++i) fputs("xxxxxxxx", stderr);
        return crash(SIGILL, "tail\n");
    }
    if (is("sleep")) pause_ms(30000);
    if (is("tree") || is("tree2")) {
        if (signal(SIGTERM, SIG_IGN) == SIG_ERR) return 93;
        pid_t pid = fork();
        if (pid < 0) return 92;
        if (pid == 0) {
            if (setsid() < 0) _exit(91);
            log_start("detached");
        }
        for (;;) pause();
    }
    if (is("remove_tmp")) return rmdir(get("TEST_TMPDIR")) == 0 ? 50 : 51;
    if (is("examine")) {
        printf("%s %s %s %s\n", get("RT_TEST_SEED"), get("RT_TEST_SUITE"),
               get("RT_TEST_ATTEMPT"), get("TEST_TMPDIR"));
        if (getenv("TEST_SHARD_INDEX") || getenv("XML_OUTPUT_FILE") || getenv("RT_GUARD"))
            return 51;
    }
    if (!strncmp(request, "hold", 4)) pause_ms(120);
    return 50;
}
