# Linux process monitor

`rt-guard` runs one executable and records what Linux observed. The Rattle engine interprets that observation using the crate's test metadata. Applications should normally use `rattle-test`.

Build and exercise the monitor independently from the repository root on x86-64 Linux.

```sh
mkdir -p build
cc -std=c11 -O2 -Wall -Wextra -Wpedantic guard/guard.c -o build/rt-guard
RT_GUARD="$PWD/build/rt-guard" python3 tests/test_guard.py -v
build/rt-guard 1000 50 0 4096 -- /bin/echo hello
```

## Invocation and framing

```text
rt-guard TIMEOUT_MS GRACE_MS MEMORY_MIB LIMIT_BYTES -- PROGRAM [ARG...]
```

| Argument | Accepted values | Meaning |
| --- | --- | --- |
| `TIMEOUT_MS` | 1–86400000 | Monotonic deadline for observing the leader's exit, including setup |
| `GRACE_MS` | 0–10000 | Maximum interval from TERM to KILL, zero requests immediate KILL |
| `MEMORY_MIB` | 0–1048576 | Per-process address space cap, zero inherits the caller's limit |
| `LIMIT_BYTES` | 1–16777216 | Maximum retained bytes for each stream independently |
| `PROGRAM` | Executable path | Passed directly to `execv` with the supplied arguments |

Drain stdout while the monitor runs. A successful capture exits with status 0 and writes a single frame. Its ASCII header ends in one LF.

```text
RHG1 KIND CODE ELAPSED_US RSS_KIB OUT_TOTAL ERR_TOTAL OUT_N ERR_N
```

The header is followed immediately by exactly `OUT_N` stdout bytes and `ERR_N` stderr bytes. Logs can contain any byte. Reject missing, inconsistent or extra bytes. For each stream the retained length is `min(TOTAL, LIMIT_BYTES)`. On truncation the monitor keeps the first `floor(LIMIT_BYTES/2)` bytes and the last remaining bytes up to the limit. The two pieces are adjacent in the frame. A match across this gap would be spurious.

| Kind | Code |
| --- | --- |
| `exit` | The leader's exit status, 0–255 |
| `signal` | The positive signal number returned by `WTERMSIG` |
| `timeout` | 0, including a cooperative exit during the grace interval |
| `cancel` | The positive cancellation signal number |
| `infra` | A positive Linux errno from setup, execution, observation or cleanup |

A normal exit with status 132 remains distinct from SIGILL. A close-on-exec status pipe distinguishes a failed `execv` from a program returning 127. The monitor itself exits with status 2 on invalid arguments and status 1 on a failed frame write. Discard partial frames on any nonzero exit. The receiver must continue draining the pipe, as the monitor gives up after ten seconds without write readiness.

`ELAPSED_US` includes cleanup and excludes writing the report. If a descheduled monitor observes the leader only after the deadline, the outcome is a timeout. `RSS_KIB` comes from Linux `getrusage(RUSAGE_CHILDREN).ru_maxrss`. It describes the largest child peak and cannot be used to infer the simultaneous memory of the whole tree.

## Process lifecycle and trust

Each invocation runs in a fresh monitor process. It refuses to supervise if it already has children, protecting background jobs inherited through an `exec`. The leader gets a new session, default signal dispositions, an empty signal mask, standard input from `/dev/null` and two independently drained pipes. Extra descriptors are closed. Core file size is set to zero. A configured `RLIMIT_AS` cap preserves any lower inherited soft limit.

The monitor blocks control signals and consumes them through `signalfd`. SIGINT, SIGTERM, SIGHUP, SIGQUIT, SIGALRM, SIGUSR1, SIGUSR2, SIGXCPU and SIGXFSZ request cancellation. The launching thread must stay alive until capture completes. Linux `PR_SET_PDEATHSIG` delivers SIGTERM when that thread dies. A second cancellation ends the grace period early.

The host keeps the only reader of the result pipe. The monitor checks that pipe before starting the test and while it runs. Loss of the reader prevents launch or triggers immediate cleanup, covering a host death before the monitor could register for parent notifications. That extra check depends on a pipe with no other readers. A regular file cannot provide this notification.

The leader's PID stays reserved with `waitid(WNOWAIT)` until the final process-group signal. The monitor also acts as a Linux child subreaper. It repeatedly reaps and signals adopted children listed in `/proc/thread-self/children`, including after normal completion and for descendants that called `setsid`. It requires both an empty child set and EOF on both streams. Failure to complete cleanup within two seconds yields an infrastructure error.

The monitor and the host kernel are outside the Rattle proof boundary. This mechanism assumes trusted programs, a mounted procfs with child lists, permission to signal descendants and normal kernel scheduling. It provides no filesystem, network, account or aggregate resource isolation. Killing the monitor itself with SIGKILL, uninterruptible kernel waits and processes that escape those assumptions can prevent cleanup. Use a disposable sandbox or cgroup when stronger containment is required.
