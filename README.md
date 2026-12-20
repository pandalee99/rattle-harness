<img align="right" src="docs/assets/mark.svg" width="64" height="64" alt="">

# Rattle Harness

**English** | [简体中文](README.zh-CN.md) | [日本語](docs/i18n/README.ja.md) | [한국어](docs/i18n/README.ko.md) | [Español](docs/i18n/README.es.md) | [Français](docs/i18n/README.fr.md) | [Deutsch](docs/i18n/README.de.md) | [Português (Brasil)](docs/i18n/README.pt-BR.md)

**Run one [Rattle][rattle] test by name. After a fix, rerun just the failures.**
`rattle-test` works with the `#[test]` functions and `rattle_test` targets
already in your Bazel project. You can also check a library's AnTT proofs on their own.

Once Bazel finishes the build and proof checks, the [Rattle engine](engine/src/run.rt)
schedules each attempt in a separate process. Reports distinguish failed proofs,
assertions, returned `Err` values, unexpected panics and timeouts. In CI, split
tests across workers and merge the results into JSON and JUnit XML.

[Download v0.2.0](https://github.com/pandalee99/rattle-harness/releases/tag/v0.2.0) | [Install](docs/installation.md) | [Platforms](docs/platforms.md) | [Commands](docs/cli.md) | [Bazel](docs/bazel.md) | [CI](examples/ci/README.md) | [Proofs](docs/verification.md)

## Read a failure

From a checkout, try this with Python 3.9+ on Linux or macOS. On Windows,
replace `python3` with `py -3`. No compiler or packages required.

```sh
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

```text
panicked at examples/failures/src/lib.rt:7:5:
assertion `left == right` failed
  left: Some(9)
 right: Some(8)
```

That [assertion](examples/failures/src/lib.rt#L7) fails on purpose.
`show` reads a saved report and returns the original exit code, **1** here.
Filtering changes only what you see. Try `examples/reports/ledger.json`
with `--all` for a passing run.

To read CI results on a machine without a checkout, take just the
[portable reader](docs/installation.md) and the JSON file.

## Run the ledger

Native testing and verification need **x86-64-v3 Linux** and Python 3.10+.
If you have `rattle-test-0.2.0-linux-x86_64.tar.gz`, follow the
[installation guide](docs/installation.md) and run `demo/run` in the
unpacked directory. This uses prebuilt programs and makes no proof claim.

To build from source, put [Rattle 3237c149][rattle] with its compiler in
`../rattle` and install Bazel 9.3.1. If you need to build the compiler too,
run `scripts/bootstrap` first. Allow several hours for a fresh bootstrap.

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

[Ledger](examples/ledger/src/lib.rt) has seven tests. Six run by default,
including an expected panic and a receipt that writes `paid 9` to stdout.
The seventh checks a million pairs of amounts.

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

## Work in an existing project

[Install the CLI](docs/installation.md) and run `rattle-test targets //...`
in your workspace. This checks the proof settings of each configured test
without compiling. A blocked target gives a reason and exit code 6.
On a Mac, you can [inspect targets from source](docs/installation.md#inspect-a-bazel-project)
before sending a build to Linux.

```sh
rattle-test run //... --seed 735 --retries 1 --fail-flaky
rattle-test rerun
```

Use the second command after a failure. It checks that each saved ID still
names the same test. A retry that passes is reported as `flaky`. With
`--fail-flaky` it still fails the job.

## Split a run across CI workers

![Two even IDs and five odd IDs give six passes and one ignored test.](docs/assets/shards.svg)

The dots show the last four hex digits of the ledger's test IDs. The open
dot is the ignored test. Save a single unsharded `list` as the plan.
[The CI example](examples/ci/README.md) runs both shards and uses `merge`
to catch missing, misplaced and duplicate cases. For Bazel-managed shards
use [`rattle_harness_test`](docs/bazel.md) instead.

## When does parallelism help?

![Median time in seconds for 32, 256 and 4,096 small tests. A shorter bar means a faster run.](docs/assets/benchmarks.svg)

With a 32-core CPU quota, four jobs took 80 ms for 32 short tests against
32 ms for the upstream script. At 4,096 tests the same comparison was
2.182 s against 4.720 s. These [0.1.0 measurements](docs/results.md)
exclude compilation and proof checks.

## What the proofs cover

[Contracts](policy/src/lib.rt) and [AnTT proofs](policy/proofs/Lib.antt)
cover decisions such as shard assignment, retries and when an observation
counts as a pass. The compiler, Python adapter, [Linux monitor](guard/README.md)
and OS remain trusted. Process isolation is for reliability. Run untrusted
test code in a separate sandbox. See the [protocol limits](docs/protocol.md)
and [verification guide](docs/verification.md).

Rattle Harness is an independent project for the Rattle research preview.
Licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE) for attribution.

[Architecture](docs/architecture.md) | [Contributing](CONTRIBUTING.md) | [Security](SECURITY.md) | [Changes](CHANGELOG.md)

[rattle]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
