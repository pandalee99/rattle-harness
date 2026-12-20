# Platform support

[中文](platforms.zh-CN.md) · [Installation](installation.md) · [Commands](cli.md)

Choose a machine by what you want to do. For example, you can check a
Bazel target on a Mac, run its tests on a Linux worker and read the
worker's JSON file on Windows.

| Task | Host | What you need |
| --- | --- | --- |
| Read a report with `show` or the `.pyz` reader | Linux, macOS, Windows | Python 3.9+ |
| Check download hashes with `bash check-bundle --verify-only full` | Linux, macOS | Bash and Python 3.9+ |
| Inspect configured rules with `targets` | Linux, macOS | Python 3.10+, Bazel 9.3.1, a trusted workspace and its dependencies |
| List cases, run, rerun, verify or merge | x86-64-v3 Linux | Python 3.10+ and the [native tools](installation.md#run-tests-or-verify-proofs-on-linux) for the command |

`targets` can run straight from the source directory. Bazel evaluates
the host's configuration, including `select()`. A target marked `eligible`
may still fail on the build machine. Use `list` on that machine for the
actual test names, after compilation and proof checks.

The Linux release needs glibc 2.34 or newer. The test monitor depends on
Linux process groups, subreapers and `/proc`. The pinned Rattle compiler
produces x86-64 programs. A container on an Arm machine does not by itself
supply the instruction set. Check the CPU features exposed to the worker,
including in a VM. For a remote workflow see [reading a saved report](cli.md#read-a-saved-report).

## What we exercised for 0.2.0

| Environment | Python | Checks |
| --- | --- | --- |
| Ubuntu 24.04.3, glibc 2.39, x86-64 | 3.12.3 | Native builds, AnTT, Bazel tests, process isolation, upgrade and report checks |
| Ubuntu 22.04.5, glibc 2.35 | 3.10.12 | Packaged CLI and proof tools |
| Debian 12, glibc 2.36 | 3.11.16 | Packaged CLI and proof tools |
| Debian 13, glibc 2.41 | 3.13.15 | Packaged CLI and proof tools |
| Fedora 43, glibc 2.42 | 3.14.7 | Packaged CLI and proof tools |
| macOS 15.5, Apple silicon | 3.9.6, 3.11.14 | Reports and download checks. Bazel analysis with 3.11 |
| Windows CPython for AMD64 under Wine 9 | 3.13.15 | Report reader, including standard input and the standalone archive |

The four additional Linux filesystems ran under PRoot on one x86-64 Linux
5.10 host. Those checks cover different user spaces on a shared kernel.
They include an upgrade from 0.1.0, the sharded ledger, a read-only working
directory, failure reporting and both AnTT kernels for Gate and Schedule.
The Wine run exercises the Windows interpreter. The repository's hosted
CI workflow includes a separate Windows runner.

On macOS and Linux the same [Rattle revision][rattle] produced identical
labels, eligibility and rejection reasons for both queries below.
Eight of 77 test targets and 289 of 302 theorem targets were eligible.
Both commands returned 6 because the selections included blocked targets.
This comparison concerns configuration only.

```sh
python3 -IB host/rattle-test targets @rattle//... --json tests.json
python3 -IB host/rattle-test targets --theorems @rattle//... --json theorems.json
```

To reproduce the reader checks, run `python3 -IB tests/test_show.py -v`
from the repository. On Windows use `py -3` in place of `python3`. For the
Linux release, see the [offline checks](offline.md) and [proof scope](verification.md).

[rattle]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
