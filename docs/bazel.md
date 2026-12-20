# Bazel integration

[中文](bazel.zh-CN.md) · [Install](installation.md) · [Verification](verification.md)

Use `bazel test` for sandboxed CI runs and Bazel-managed shards. Use
`bazel run //:rattle-test -- …` to discover several suites, inspect names or
rerun failures from a local checkout. Both paths consume the same
[compiler-generated test catalog and executables](protocol.md).

To inspect targets before a build, run
`python3 -IB host/rattle-test targets //...` from the source directory.
This also works on [macOS](installation.md#inspect-a-bazel-project).
Invoking `bazel run //:rattle-test` builds the native launcher and engine
and requires Linux.

## Run the example

This module pins Bazel 9.3.1 and targets x86-64 Linux with the x86-64-v3
instruction set. Install Bazelisk as `bazel`, GCC, Python 3, Rustup and the
GNU build tools on that host. The complete [Rattle checkout][upstream]
needs its sibling `antt/` and `x86-model/` directories. Keep the compiler
and sources at the same revision.

From the harness repository, if you need to provision Rattle, run the
following once. The [upstream bootstrap guide][bootstrap] estimates four
to six hours on twelve cores with 32 GiB RAM.

```sh
git clone https://github.com/anthropics/rattle.git ../rattle
git -C ../rattle checkout 3237c1496bb7566637d2bacf51c67d8c984d4e56
(cd ../rattle/antt && rustup target add x86_64-unknown-linux-musl)
(cd ../rattle/rattle && ./bootstrap.sh)
```

If you already have `build/rattle`, set the Rattle module path in
[MODULE.bazel](../MODULE.bazel) or put a local override in the untracked
`user.bazelrc`. A local archive directory can reduce network traffic.

```text
common --override_module=rattle=/absolute/path/to/rattle/rattle
common --distdir=/absolute/path/to/archives
```

When using a custom checkout, set `export RATTLE_SOURCE=/absolute/path/to/rattle`
as well. Installation and packaging need the matching source tree and license
files. The variable names the checkout root, one directory above the Bazel module.

The first build checks the logic and the standard library. Allow time for
that step before judging test latency.

```sh
bazel build //:rattle-test
bazel run //:rattle-test -- list //examples/ledger:ledger_test
bazel test --nocache_test_results //examples/ledger:ledger_test
bazel test --test_filter='*::writes_paid_amount' //examples/ledger:ledger_test
bazel test --test_arg=--ignored //examples/ledger:ledger_test
```

With `--batch`, Bazel holds its output-base lock until the invoked program
exits. Use the installed CLI, or ask Bazel to write a launcher and execute
it after Bazel releases that lock. This allows the CLI to run its own queries.

```sh
mkdir -p build
bazel --batch run --script_path="$PWD/build/list-ledger" //:rattle-test -- list //examples/ledger:ledger_test
build/list-ledger
```

[Ledger](../examples/ledger/src/lib.rt) has seven cases. Six run by
default, including an expected panic, return-status and `Result` tests,
and a write of `paid 9`. The I/O contract on `write_receipt` constrains
the write request to stdout and the supplied bytes. The test checks
that the host accepted all seven bytes including the newline. An
exhaustive comparison against `checked_sub` is marked ignored.
The test rule uses two shards.
Inspect their JUnit reports with

```sh
find bazel-testlogs/examples/ledger/ledger_test -name test.xml
```

## Add the harness to another project

For an existing Rattle project, keep the project's toolchain settings. Add
the following to the root `MODULE.bazel` and adjust the paths. Declare the
Rattle dependency once. The [root module owns local overrides][overrides].

```starlark
bazel_dep(name = "rattle")
bazel_dep(name = "rattle_harness")
local_path_override(module_name = "rattle", path = "../rattle/rattle")
local_path_override(module_name = "rattle_harness", path = "../rattle-harness")
```

For a new root, the following creates a small project alongside both
checkouts. It inherits the matching Rust nightly hashes and Bazel options.
Run it from a checkout named `rattle-harness`. The first command refuses
to overwrite an existing project.

```sh
(
  set -eu
  mkdir ../wallet
  sed 's/module(name = "rattle_harness")/module(name = "wallet")/' MODULE.bazel > ../wallet/MODULE.bazel
  cat >> ../wallet/MODULE.bazel <<'EOF'
bazel_dep(name = "rattle_harness")
local_path_override(module_name = "rattle_harness", path = "../rattle-harness")
EOF
  cp .bazelrc .bazelversion ../wallet/
  cp -R examples/ledger/src examples/ledger/proofs ../wallet/
  sed 's|"//bazel:defs.bzl"|"@rattle_harness//bazel:defs.bzl"|' examples/ledger/BUILD.bazel > ../wallet/BUILD.bazel
  cd ../wallet
  bazel test //:ledger_test
  bazel run @rattle_harness//:rattle-test -- list //:ledger_test
)
```

A package with a library called `ledger` needs just one additional rule.

```starlark
load("@rattle_harness//bazel:defs.bzl", "rattle_harness_test")

rattle_harness_test(
    name = "ledger_test",
    crate = ":ledger",
    args = ["--jobs", "2", "--timeout", "5"],
    shard_count = 2,
    size = "small",
)
```

`crate` names a `rattle_library` or `rattle_binary`. The macro creates a
manual upstream `rattle_test` and binds its programs to a native Bazel test
rule. The generated test has the `rattle-harness-internal` tag to keep
automatic discovery from scheduling both runners.

### Keep an existing upstream target

If your BUILD file already defines `rattle_test(name = "ledger_test", …)`,
point `native_test` at that target. This also preserves the upstream
harness build options, including a custom processor or logic. Both
generated programs and the crate's `.tests` target must be
visible from the package containing the wrapper.

```starlark
rattle_harness_test(
    name = "ledger_parallel_test",
    crate = ":ledger",
    native_test = ":ledger_test",
    shard_count = 4,
)
```

The existing target remains runnable. During a migration, selecting both
targets exercises the same cases twice. To run only the wrapper by default,
mark the old target `tags = ["manual"]`. Set runner arguments, `data` and
environment on the wrapper. The original runner's positional timeout argument
belongs to the original runner.

See [the compatibility suite](../examples/upstream/BUILD.bazel) for six
existing Rattle targets and an upstream binary with no original test rule.

```sh
bazel test //examples/upstream:compatibility
bazel run //:rattle-test -- run //examples/upstream/...
bazel test --nocache_test_results @rattle//tests/runner/stack:stack_test
bazel test --nocache_test_results //examples/upstream:stack_test
```

## Select cases and collect reports

| Need | Setting |
| --- | --- |
| Match a substring | `--test_filter=pays_in_full` |
| Match a whole qualified name with wildcards | `--test_filter='ledger::tests::receipts::*'` |
| Pass a harness switch | `--test_arg=--show-output` |
| Set a case timeout | `--test_arg=--timeout --test_arg=2` |
| Limit test processes per shard | `--test_arg=--jobs --test_arg=2` |
| Disable configured shards for a local run | `--test_sharding_strategy=disabled` |
| Re-execute a cached result | `--nocache_test_results` |

For a single failure, copy the `reproduce` command from the test log.
It disables sharding and result caching. Its `--test_arg=--replay-case`
narrows repeated `--exact` flags in the target's `args`, uses one job and
suppresses changes to the failure index even if `args` sets `--state`.
Other filters still apply. A missing match fails the replay.

Bazel supplies [the test environment][test-env]. `TESTBRIDGE_TEST_ONLY`
intersects with the harness's selectors. `*` matches any number of bytes,
`?` matches one and all other characters are literal. Each shard runs the
selected IDs whose remainder modulo `TEST_TOTAL_SHARDS` equals its
zero-based `TEST_SHARD_INDEX`. Even an empty shard acknowledges
`TEST_SHARD_STATUS_FILE`. JUnit goes to `XML_OUTPUT_FILE`. Let Bazel
choose that path so repeated runs and shards write independent reports.

Bazel's `timeout` limits the entire shard. The harness's `--timeout`
covers one attempt, including transfer to the I/O executable. Budget
time for retries and cleanup. Bazel can run several shards concurrently,
each with its own `--jobs` limit. Use `--local_test_jobs` to bound the
number of local Bazel test actions. Set `flaky` only if rerunning a whole
Bazel target is intentional.

Use `data` for files, `env` for explicit environment entries and
`env_inherit` for selected inherited names. Tests should write under
`TEST_TMPDIR`. The [downstream test](../bazel/downstream.rt) reads a
file from `TEST_SRCDIR` and `TEST_WORKSPACE`. The adapter expects a Linux
runfiles tree, `/bin/sh` and `python3` on the execution host.

## What gets checked

- The macro binds `CrateInfo.test_list` from `NAME.tests` to the two
  executable targets. An aspect checks their original source labels and
  direct crate dependencies during analysis. A mismatched pair fails
  before any test runs.
- The supported path requires pure Rattle executables and full proofs
  of the selected test crate. The rule rejects omitted, deferred or
  sliced proofs on these direct targets, additional axioms, foreign
  images and conditional verdicts. It checks each executable's auxiliary
  `.tests` library as well. Transitive libraries such as `std` can be
  sliced. Rattle's program verdict checks the code the program reaches.
  This gives no claim about unused library code.
- For independently trusted artifacts, the CLI accepts
  `rattle-test run --suite LABEL LIST PLAIN IO`. This mode executes the
  supplied files without establishing a proof verdict.
- The [upstream rules][rules] build the executable verdicts. The I/O
  harness can be a zero-byte file when there are no I/O cases. With I/O
  cases it checks that their initial I/O requirements can be established.
- `--define=checked=off` requests local checks of the logic and library,
  avoiding imported prechecked archives. Normal Bazel action caching still
  applies. Use trusted caches. `--run_validations` includes auxiliary
  proofs of the library and test code. The wrapper explicitly forwards
  the engine's [validation group][validations] across its implicit
  dependency. `*.dev` and `--nobuild` are useful diagnostics and supply
  no verdict.
- The developer CLI resolves tool paths before returning to Bazel's
  [original working directory][run-env]. A native test action already
  has its catalog and executables as runfiles and runs no nested Bazel
  commands. Bazel needs the executable verdicts to launch a test, but
  independent validation actions can run concurrently with tests. A
  passing test XML alone is insufficient. Require Bazel's overall success.
  The standalone CLI waits for the whole build to succeed before starting
  any tests and distinguishes compilation, proof and infrastructure exits.

### Matching the configuration under review

The CLI compares the configuration IDs inspected by `cquery` with the
completed targets in the build event stream. In Bazel 9, `cquery` can
inherit `test` lines from `.bazelrc`. The CLI normalizes `--test_timeout`
for the two non-executing commands to support the upstream checkout.
Other test-only settings can still produce a `proof_configuration` error.
Put common build options on `build` lines, and isolate flags used only for
`bazel test` in a named configuration. Do not bypass a checksum mismatch.
The standalone CLI also needs a complete event stream with overall
success and no failed validation, even if a launcher returns zero.

For a fresh consumer with its own output directory, run the downstream
integration check. It verifies dependency bindings, validation groups,
rejection of mismatched and incomplete proofs, per-case XML, filtered
and empty shards, and an explicit run of the ignored test.

```sh
python3 bazel/check_rules.py --rattle ../rattle/rattle
```

## Export the paired executables

To export just the compiler's catalog and paired executables from a
wrapper, add the `rattle_suite` output group. Keep validations enabled
and obtain the paths from the same invocation's build events. The
release scripts also compare each copied file with its event digest.

```sh
bazel build --define=checked=off --run_validations --output_groups=+rattle_suite \
  --build_event_json_file=ledger.bep //examples/ledger:ledger_test
```

This group omits arbitrary project runfiles and environment entries. Use
the Bazel target for cases that depend on them. Supplied-file mode cannot
attest the provenance of an executable.

## Exercise the failure paths

The [manual failure suite](../examples/failures/src/lib.rt) deliberately
fails. One command selects an assertion failure. The other selects an
ignored nonterminating case and applies a short deadline.

```sh
bazel test --test_filter=wrong_balance //examples/failures:failures_test
bazel test --test_arg=--ignored --test_arg=--timeout --test_arg=0.2 //examples/failures:failures_test
```

The templates in [examples/invalid](../examples/invalid) stay outside
Bazel package discovery. To reproduce a build rejection from the harness
root, choose `compile` for an unresolved name, `proof` for a false
postcondition or `io` for an impossible test precondition.

```sh
(
  set -eu
  case_name=proof
  pkg=$(mktemp -d negative-XXXXXX)
  trap 'rm -rf "$pkg"' EXIT
  cp -R "examples/invalid/$case_name/." "$pkg/"
  cp examples/invalid/BUILD.bazel.in "$pkg/BUILD.bazel"
  bazel run //:rattle-test -- verify "//$pkg:broken_test"
)
```

[upstream]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[bootstrap]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source
[rules]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/rules.bzl
[overrides]: https://bazel.build/rules/lib/globals/module#local_path_override
[test-env]: https://bazel.build/reference/test-encyclopedia
[run-env]: https://bazel.build/docs/user-manual#running-executables
[validations]: https://bazel.build/extending/rules#validation-actions
