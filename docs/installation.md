# Installation

[中文](installation.zh-CN.md) · [First run](../README.md) · [Bazel integration](bazel.md)

## Download 0.2.0

* [Quick start ZIP](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/rattle-harness-0.2.0-quickstart.zip) includes an offline manual, sample reports, the Linux runner and AnTT tools. Unzip it and open `guide.html`.
* [Linux CLI](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/rattle-test-0.2.0-linux-x86_64.tar.gz) runs tests in your project. Building Bazel targets also requires the toolchain listed below.
* [Portable reader](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/rattle-report-0.2.0.pyz) opens CI reports with just Python.

Check downloads against [SHA256SUMS](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/SHA256SUMS) before running them. The signed
`v0.2.0` tag records the digest of that file. For a full offline rebuild,
follow the packaging instructions at the end of this guide.

## Read a report on macOS, Linux or Windows

From the Harness source directory, open the sample with Python 3.9 or
later. On macOS or Linux, run

```sh
python3 host/rattle-test show examples/reports/ledger.json
```

On Windows, run

```powershell
py -3 host/rattle-test show examples/reports/ledger.json
```

Replace the sample path with your own JSON report. `show` displays the
version that produced the report and returns the recorded exit code. It
uses only Python's standard library, runs no commands and rechecks no proofs.

For a machine without a checkout, the single-file reader
`rattle-report-0.2.0.pyz` accepts the arguments after `show`. Check the
file against a trusted SHA-256 digest, then run it alongside a downloaded
report. It works without unpacking or installing anything.

```sh
python3 rattle-report-0.2.0.pyz run.json --all
```

```powershell
py -3 rattle-report-0.2.0.pyz run.json --all
```

To make the reader yourself, run `python3 -IB scripts/dist_reader.py`
from the source directory. The program and its checksum are in `dist/`.

## Inspect a Bazel project

On Linux or macOS, use Python 3.10+ and Bazel 9.3.1 to check the selected
proof settings. For this example, place the [Rattle checkout][upstream]
at `../rattle` or set `RATTLE_SOURCE` to its absolute path. You can skip
compiler bootstrap. Run from the Harness source directory.

```sh
python3 -IB host/rattle-test targets //examples/... --json inventory.json
python3 -IB host/rattle-test show inventory.json --all
```

In another workspace, use the absolute path to `host/rattle-test` and
replace `//examples/...` with a local target pattern. Bazel loads project
code and may fetch host tools, including the pinned Rust toolchain. Use
trusted workspaces. The Linux cache archive omits the macOS toolchain.
See [platforms](platforms.md) for the checks behind each command.

## Run tests or verify proofs on Linux

Use **x86-64-v3 Linux** for native execution, Bazel builds and AnTT
checks. A Linux VM must expose the v3 instructions to the guest. A
container inherits the host CPU. You can also run these commands on a
compatible remote host and read its reports locally.

| Goal | Requirements on the Linux host |
| --- | --- |
| Run the packaged demo or a supplied `--suite` | Binary archive, glibc 2.34+, Python 3.10+, writable executable temporary storage and readable `/proc` |
| Check Gate and Schedule offline | The runtime and [proof tools](proof-tools.md) archives |
| List test cases, build or verify Bazel targets | CLI, [pinned Rattle module][upstream] and matching compiler, Bazel 9.3.1, GCC, GNU tools and network access or a populated Bazel cache |
| Build the CLI from source | Python 3.10+ and the same Bazel toolchain. The local C compiler determines the guard's libc requirement |
| Bootstrap Rattle or build the proof tools | Rustup, pinned Rust nightly and Cargo dependencies. Bootstrap also needs the musl target |

The Linux monitor uses `signalfd`, subreapers, process groups and
`/proc/thread-self/children`. The CLI needs no pip packages, daemon or
service account. The full offline build requires Python 3.11+.

## Check the release files

Start in the directory containing the archives and their checksums.
Authenticate the checksums independently and review `check-bundle`
before using it. Stop if any check fails.

The [offline kit](offline.md) contains all seven archives, their checksums,
the checker and a bilingual guide. On Linux, unpack the kit and run the demo.

```sh
sha256sum -c rattle-harness-0.2.0-offline-linux-x86_64.tar.sha256
tar -xf rattle-harness-0.2.0-offline-linux-x86_64.tar
cd rattle-harness-0.2.0-offline-linux-x86_64
sha256sum -c SHA256SUMS
bash check-bundle smoke
```

For separate archives, put the matching `check-bundle` alongside them.
The source copy is `scripts/check-bundle`. You can list filenames with Bash
alone and verify digests with Python 3.9+ available as `python3`, even on
a non-Linux host.

```sh
bash check-bundle --list full
bash check-bundle --verify-only full
```

`--verify-only` compares archives with their `.sha256` files without
unpacking or running the contents. It cannot authenticate their origin.
Each mode includes the preceding checks. `smoke` needs the runtime archive
and checksum, `proof` adds the proof tools and `full` and `upstream` use
all seven pairs.

| First needed for | File | Purpose |
| --- | --- | --- |
| `smoke` | `rattle-test-0.2.0-linux-x86_64.tar.gz` | Install the CLI, run the ledger on two shards, merge reports, check JSON and JUnit counts and run the ignored case |
| `proof` | `rattle-proof-tools-3237c149-linux-x86_64.tar.gz` | Recheck Gate and the pinned Schedule library with both AnTT kernels |
| `full` | `rattle-upstream-3237c149.bundle` | Clone the upstream repository and verify its commit and history |
| `full` | `rattle-3237c149-linux-x86_64.tar.gz` | Supply the matching upstream compiler |
| `full` | `rattle-harness-0.2.0-src.tar.gz` | Supply the Harness sources, tests and reviewed proofs |
| `full` | `bazel-9.3.1-linux-x86_64.tar.gz` | Run the official Bazel executable |
| `full` | `rattle-harness-bazel-repos-9.3.1-linux-x86_64.tar.gz` | Check the dependency inventory and build with Bazel downloads disabled |

On Linux, choose one command. The script reports all missing or unreadable
files before creating a workspace.

```sh
bash check-bundle smoke
bash check-bundle proof
bash check-bundle full
bash check-bundle upstream
```

All four runs use Bash, GNU coreutils, tar and gzip. The script stops
on failure and prints the location of the workspace containing `prefix/`
and `reports/`. To choose its location, pass a new directory as a second
argument. It must be writable and allow execution.

The `full` mode also needs Python 3.11+ for the inventory, Git, GCC,
`cmp` and GNU build utilities. It uses the packaged compiler, runs `scripts/test`,
compares rebuilt and packaged engine bytes, then invokes `scripts/recheck.py`.
The [Bazel 9.3.1](https://github.com/bazelbuild/bazel/releases/tag/9.3.1)
archive includes the unmodified Linux executable, component licenses and
official checksum URL. The [repository cache](bazel-cache.md) contains
only build inputs. Prebuilt tests need neither archive.

After `full`, `upstream` runs the installed CLI
in Rattle's own workspace with a fresh output base and Bazel downloads
disabled. It checks that unsupported mixed proof configurations are
refused and compares artifacts for [388 selected targets](results.md)
(8 runtime, 289 crate theorems and 91 AnTT tests). Allow extra disk space
for compiler proofs. The two large verification batches allow two hours
per Bazel invocation. This leaves the CLI's default timeout unchanged.

For both build modes, avoid whitespace in paths. If `/tmp` is mounted
with `noexec`, set `TMPDIR` to an executable filesystem. To reduce the
default eight Bazel jobs, use `RATTLE_BUILD_JOBS=2 bash check-bundle full`.
One compiler proof can still need several GiB.

## Binary release

From the download directory, try the launcher in place. The last three
commands install it under your home directory and check the installed version.

```sh
sha256sum -c rattle-test-0.2.0-linux-x86_64.tar.gz.sha256
tar -xzf rattle-test-0.2.0-linux-x86_64.tar.gz
cd rattle-test-0.2.0-linux-x86_64
bin/rattle-test --version
demo/run --show-output
scripts/install "$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
rattle-test --version
```

The installer owns `bin/rattle-test`, `libexec/rattle-test/` and
`share/doc/rattle-test/` under your prefix. Keep the symlink and private
directory together. To uninstall, confirm the prefix and remove those
three paths. The demo stays in the unpacked directory. Each project may
also keep a failure index in `.rattle-test/`.

Before replacing files, the installer locks the prefix, lists one test
with the staged engine and runs the launcher through the staged monitor.
It rejects unrelated paths, extra files and symlinks in installation
subdirectories. Use a different prefix for a second version. The installer
attempts rollback on failure, but power loss or SIGKILL can interrupt it.
Avoid upgrading while other jobs are starting the CLI.

## Optional standalone proof tools

With `rattle-test` on `PATH`, return to the download directory. The
[proof tools](proof-tools.md) check Gate and the 13 pinned Schedule
statements with both AnTT kernels, offline and without Bazel.

```sh
sha256sum -c rattle-proof-tools-3237c149-linux-x86_64.tar.gz.sha256
tar -xzf rattle-proof-tools-3237c149-linux-x86_64.tar.gz
cd rattle-proof-tools-3237c149-linux-x86_64
export ANTT="$PWD/bin/antt" ANTT_CORE="$PWD/bin/antt-core"
rattle-test verify --antt gate --show Gate.has-proof
rattle-test verify --antt schedule --expect schedule/statements.json --json checked.json
```

## Source checkout and compiler

If you already have a checkout, start at its root. To use local archives,
set `downloads` to their absolute directory, for example
`downloads="$HOME/Downloads"`.

For a source archive, start in the download directory with no existing
`rattle-harness/`. Save that location before entering the extracted tree.
Keep the symbolic links intact and use the same shell for the steps below.

```sh
downloads="$PWD"
sha256sum -c rattle-harness-0.2.0-src.tar.gz.sha256
tar -xzf rattle-harness-0.2.0-src.tar.gz
cd rattle-harness
```

Keep the complete upstream checkout beside Harness so its source links resolve.

```text
projects/
  rattle-harness/          this repository
  rattle/
    antt/
    x86-model/
    rattle/
      build/rattle         the upstream compiler
```

The pinned upstream commit is
`3237c1496bb7566637d2bacf51c67d8c984d4e56`. Upstream describes the
[hardware, time and trust requirements][bootstrap]. Allow at least 32 GiB
RAM for bootstrap. A first build of the logic and standard library also
takes time. Install [Bazelisk](https://bazel.build/install/bazelisk) as
`bazel` or use Bazel 9.3.1 directly. Bash 4.4+ and GNU coreutils 8.31+ are
required for upstream bootstrap.

To create `../rattle` from the optional Git bundle, run these commands
from the Harness root. The checksum names a file relative to the download
directory, so the check runs there in a subshell. Confirm the printed
commit matches the pin above. Cargo and Bazel still need network access
or a trusted cache for their dependencies.

```sh
(cd "$downloads" && sha256sum -c rattle-upstream-3237c149.bundle.sha256) &&
    git clone -- "$downloads/rattle-upstream-3237c149.bundle" ../rattle
git -C ../rattle rev-parse HEAD
```

### Build the compiler from source

```sh
scripts/bootstrap
scripts/build
scripts/demo
```

`scripts/bootstrap` clones Rattle if missing, rejects the wrong revision
and preserves an existing compiler. A fresh bootstrap recreates the stage
directories and can take several hours, with long gaps between log lines.

### Use the prebuilt compiler

Skip this block if you have the pinned checkout in `../rattle`. Otherwise,
clone it from GitHub.

```sh
git clone https://github.com/anthropics/rattle.git ../rattle
git -C ../rattle checkout --detach 3237c1496bb7566637d2bacf51c67d8c984d4e56
```

Proceed only if you trust the supplied executable and the checkout has
no existing `../rattle/rattle/build/rattle`. From the Harness root, run

```sh
(cd "$downloads" && sha256sum -c rattle-3237c149-linux-x86_64.tar.gz.sha256) &&
    tar -xzf "$downloads/rattle-3237c149-linux-x86_64.tar.gz" -C ../rattle/rattle
scripts/build
scripts/demo
```

The archive contains the upstream compiler and its notices. It has no
preaccepted program proofs. The build still checks the logic, standard
library and harness. The separate AnTT command-line tools can be built on
demand by `scripts/check-schedule --both`.

### Custom paths

For a checkout at `/opt/rattle`, run `export RATTLE_SOURCE=/opt/rattle`.
The build scripts and CLI locate the inner Bazel module from this outer
directory. For raw `bazel` commands add a line like the following to the
untracked `user.bazelrc` in this checkout.

```text
common --override_module=rattle=/opt/rattle/rattle
```

Use `export BAZEL=/absolute/path/to/bazelisk` to select a launcher. A local
archive mirror can be set with `common --distdir=/path/to/archives`.
Only use caches and Bazel configurations you trust.

## Prepare a repeatable build without Bazel downloads

If you have the [optional repository archive](bazel-cache.md), extract
and check it as described there. Use the extracted directory as `repos`
below. To populate your own cache, follow the steps here.

On a connected build host, use a new repository cache outside the source
tree. With the sibling checkout and matching compiler in place, run

```sh
cache="$(mktemp -d)"
bazel --batch --output_user_root="$cache/fetch" fetch --lockfile_mode=error \
    --repository_cache="$cache/repos" --repo_contents_cache="$cache/contents" //...
printf '%s\n' "$cache/repos"
```

Move the entire `repos` directory, including `content_addressable`, to
the offline host. Keep its contents and digests intact. For normal builds
place these two lines in `user.bazelrc` with the absolute path adapted.

```text
common --repository_cache=/opt/cache/repos
common --repository_disable_download
```

This covers the external repositories needed by this module on the same
platform. It assumes an installed Bazel 9.3.1, matching system tools, full
upstream checkout and compiler. It does not fetch the bootstrap's Cargo
dependencies. Repository download controls do not provide network isolation.
To compare an unpacked release with a fresh build on a matching toolchain,
pass the repository cache directly to `scripts/check-release`. This check
ignores local Bazel rc files, including `user.bazelrc`.

## Check the installation

From the Harness root, verify the library, list its cases and run the test
target through both launchers.

```sh
export PATH="$PWD/build:$PATH"
rattle-test verify //examples/ledger:ledger
rattle-test list //examples/ledger:ledger_test
rattle-test //examples/ledger:ledger_test --show-output
bazel test --nocache_test_results //examples/ledger:ledger_test
```

For a user-local source installation run `scripts/install "$HOME/.local"`.
The source installer builds before copying. It includes only the guides
and example sources named in the installer.

## Recreate the release files

In a Git checkout with no tracked changes, `scripts/dist-source` exports
the committed files under `rattle-harness/`, preserving executable bits and
symbolic links. It writes the source archive, its checksum and the matching
`check-bundle` script to `dist/`. This step needs no compiler. To export just
the upstream Git bundle, use `scripts/dist-upstream source`. It checks a
fresh clone with `git fsck --full` before replacing the previous bundle.

To produce the entire set, start with a clean Harness checkout on the
Linux build host. Bootstrap the pinned compiler from source first so its
Cargo build products and notices are available. Prepare the dedicated
`$cache/repos` directory as above. Substitute the path to the original
Bazel 9.3.1 Linux executable in the following commands.

```sh
scripts/dist-source
scripts/dist
scripts/dist-upstream all
scripts/dist-bazel /path/to/bazel-9.3.1-linux-x86_64
python3 -B scripts/dist_cache.py --pack "$cache/repos"
python3 -B scripts/dist_kit.py dist
(cd dist && bash check-bundle full)
```

`scripts/dist` runs the packaged demo before writing the binary archive.
`scripts/dist-upstream all` produces the upstream Git bundle, compiler and
proof tools. Keep each archive with its checksum. `dist_kit.py` combines
the seven archives and checker into the offline tar. It checks the
source files, installed guides, launcher link and executable bits against
the checkout and expected layout. Use `scripts/check-release` for a
separate comparison with freshly built native programs. The final command
checks the individual archives in a fresh workspace.

## Diagnose setup failures

| Symptom | Check |
| --- | --- |
| Missing `build/rattle` | Check the inner path and compiler revision. `scripts/build` does not bootstrap implicitly |
| Unsupported CPU | Compare `lscpu` with x86-64-v3. Use a host exposing AVX2. A v4 test binary can require additional instructions |
| Build timeout | The default is 1,800 seconds per Bazel invocation. Use `--build-timeout 7200` for a cold build |
| Unable to monitor a child | Check `/proc`, process and file descriptor limits, and container policies. A monitor failure exits 3 |
| Process aborts at startup | Check memory limits. Rattle reserves 256 MiB of virtual table space by default. Try the inherited OS limit |
| Earlier compiler after switching checkout | Check `RATTLE_SOURCE`, `user.bazelrc` and the resolved Bazel module. Rebuild the runner |

[upstream]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[bootstrap]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source
