# Command reference

[中文](cli.zh-CN.md) · [Install](installation.md) · [JSON Schema](report.schema.json) · [Protocol](protocol.md)

```text
rattle-test [run] [LABEL ...] [options]
rattle-test targets [LABEL ...] [--json FILE] [--junit FILE] [options]
rattle-test list [LABEL ...] [options]
rattle-test rerun [LABEL ...] [--from REPORT] [options]
rattle-test show REPORT [-k TEXT] [--all] [--show-output]
rattle-test merge --plan PLAN.json REPORT.json ... [--json FILE] [--junit FILE] [--state FILE] [-q]
rattle-test verify [LABEL ...] [options]
rattle-test verify --antt DIR [--show QUALIFIED_NAME ... | --expect FILE] [options]
rattle-test --version
```

Run a command with `--help` for its exact options. Put multiple positional
labels together. Quote wildcard selectors so the shell leaves them intact.

| Command | Work performed |
| --- | --- |
| `run`, the default | Query for Rattle tests, build with validations, read each compiler catalog, then start a fresh plain process per attempt and a second process if it requests I/O |
| `targets` | Inspect configured Bazel test rules and report proof settings that would block a run. No build or proof check |
| `list` | Perform the same discovery and build, but never launch a test. The listing goes to stdout. `--json -` replaces it with JSON |
| `rerun` | Load failed identities and build again. Check the suite, 64-bit item ID and full name before starting any process |
| `show` | Read a saved report or standard input and return the recorded exit code |
| `merge` | Reconcile worker reports against an unsharded plan, in plan order. No build or test launches. Only writes a failure index with `--state` |
| `verify` | Check test builds, AnTT libraries, named Rattle libraries and programs, or crate theorems. Starts no tests |

## Read a saved report

Use `show` with a schema 1 report from any of the other commands. From a
source checkout, Python 3.9+ is sufficient. On Windows use `py -3` in place
of `python3`. The viewer does not need access to the original workspace.

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/ledger.json -k receipts --show-output
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance
```

The third command returns 1. Filtering never changes the recorded status
or totals. `show` prints failures, flaky cases, interruptions, listed tests
and blocked targets by default. Use `--all` to include passing and ignored
cases and eligible targets. `-k TEXT` or `--filter TEXT` selects test rows by
a case-sensitive substring of the name or suite, including passes.
`--show-output` adds captured streams for the displayed cases.
For a merged report, `show` also lists unsuccessful shards. Use `--all`
to see each shard's selected count and exit code.

If tests run on a Linux machine, save the report locally. Replace `worker`
and `project` with your SSH destination and remote directory. An installed
`rattle-test` must be on the worker's path.

```sh
ssh worker 'cd project && rattle-test run //... --json - --no-state' > run.json
python3 host/rattle-test show run.json
```

You can also pipe JSON to `python3 host/rattle-test show -`. Keep the
original worker status in CI. A pipeline may hide a transport failure.
The viewer checks the fields it uses, including summary counts, and
returns 3 for unreadable or inconsistent input. It never executes paths
from the report or writes a failure index. Use `merge` on Linux for
shard coverage and verdict replay. Neither command authenticates a worker.

## Targets and proof checks

Supply labels such as `//service:payments_test` or patterns such as
`//service/...`. Default discovery uses `//...`. Patterns select
`rattle_test` and `rattle_harness_test` targets. Explicitly name a
`manual` target to include it. A `verify` pattern discovers tests and
the libraries behind upstream `antt_library` checks. Name Rattle library or
binary labels individually to check those on their own. For AnTT, either
the library label or its generated `_test` label resolves to the library.

```sh
rattle-test targets //... --json build/targets.json
rattle-test list //examples/ledger:ledger_test
rattle-test verify //policy:policy //engine:rattle_core
rattle-test verify //verification:schedule @rattle//logic/generated:generated
rattle-test verify @rattle//tests/rules:theorem --json build/theorem.json
rattle-test targets --theorems @rattle//compiler/backend/abi/...
rattle-test verify --theorems @rattle//tests/rules:all
rattle-test run '@rattle//tests/runner/...' -j 4
```

For work on the compiler, `targets --theorems` and `verify --theorems`
select only upstream `theorem_test` rules, **including manual targets**
in the requested pattern. This opt-in is useful when ordinary builds
defer expensive proofs. The default scope is `//...`. A blocked target
fails the group. Narrow the pattern or pass exact labels for a smaller
review. Without this option, `verify` accepts exact theorem labels
alongside other targets. `--theorems` cannot be used with `--antt`.

`build.theorem_targets` maps labels to the configured crates. Successful
verification also records `build.theorem_checks` with the crate, whether
ordinary builds defer its proof, the artifact's short path, byte length
and SHA-256. A crate theorem covers neither a program verdict nor a
runtime test. See [proof scope](verification.md#library-theorems).

`targets` stops after query and configured analysis. By default it shares the test
scope and proof requirements of `list`. It reports all inspectable
targets in label order. `build.status` is `inspected` and
`build.inspections` contains `eligible` or `blocked` with the implicated
dependency and reason for each refusal. Exit 6 indicates one or more
blocked targets, 5 indicates no targets. `-q` shows only blocked rows,
`--json -` keeps stdout machine-readable. A Bazel analysis failure may
prevent the inventory from being produced. Configuration eligibility
cannot establish compilation, proof or runtime success.

On [macOS or Linux](platforms.md), invoke `targets` from a checkout with
`python3 -IB host/rattle-test targets //...`. It inspects the current
host's Bazel configuration. A worker can resolve `select()` differently.
No instruction set check runs during inspection. A native command checks
the worker's CPU and inspects the graph again before building.

`run`, `list` and Bazel `verify` use Bazel query, a real build with default output groups and
validations, the Build Event Protocol, configured runfiles and the execution
root. A runner-only filter never removes obligations from a build. See
[verification](verification.md) for unsupported proof configurations.

| Option | Meaning |
| --- | --- |
| `--bazel PATH` | Launcher executable, default `$BAZEL` or `bazel` |
| `--build-timeout SEC` | Deadline per Bazel or proof tool command, from 0.001 to 86,400 seconds. Default 1,800 |
| `--suite LABEL LIST PLAIN IO` | Existing artifacts, repeatable. Unavailable in `verify`. Cannot be mixed with Bazel targets |

A direct suite skips the build by explicit request. It cannot attest the
programs' proofs. `list` can display a manifest alone but still takes four
arguments. For `list --json`, supply both readable programs to make a plan
usable by `merge`. The I/O program may be a zero-byte placeholder if the upstream
compiler emitted one. The catalog must contain at least one valid record.
Do not mix files from different builds.

```sh
rattle-test run --suite ledger demo/ledger.test-list demo/ledger-plain demo/ledger-io
```

The standalone CLI uses the configured rule's `env` and runfiles tree.
It inherits the host environment and runs its own plan across targets.
Use `bazel test` for Bazel's sandbox, target `args`, test cache, outer
timeouts, test environment policy, and automatic `shard_count`. A numeric
timeout passed to the legacy upstream runner is taken as a suite default.

### Standalone AnTT

```sh
rattle-test verify --antt examples/gate --show Gate.has-test --show Gate.has-proof --json gate.json
rattle-test verify --antt examples/gate --expect gate.json --json current.json
```

`--antt DIR` takes a project directory containing `antt-project.json` and
`src/`. It checks the entire local library and the modules it reaches in
a private, initially empty cache. The two AnTT kernels then independently
recheck the finished terms. This command accepts no Bazel labels, custom
axioms, proof holes or trusted interfaces. It allows the project's named
native extensions and records them. A name passed to `--show` must resolve
to a definition. Repeat it to require several. The JSON `audit` field
records statement hashes, item counts and the kernel build.
Use `--expect FILE` with an independently reviewed successful `--show`
report to check the same names, their dependency hashes and enabled
extensions. A change fails the run with code 6. Use a different path for
the new report. `--show` and `--expect` are mutually exclusive.

Install `antt` and `antt-core` from the pinned checkout. The CLI looks at
`ANTT` and `ANTT_CORE`, then `PATH`, then `RATTLE_SOURCE`. See
[the verification guide](verification.md) for build instructions.

## Selection

Different selector groups intersect. Repeating a positive selector gives
alternatives. Any matching exclusion wins. All matching is case-sensitive.

| Option | Selects |
| --- | --- |
| `-k TEXT`, `--filter TEXT` | Substring of the crate-qualified path |
| `--exact NAME` | Entire path including crate and modules |
| `--module PATH` | Enclosing module, including descendants, on a `::` boundary |
| `--glob PATTERN` | Entire path with `*` for zero or more bytes and `?` for one. They can cross `::` |
| `--exclude TEXT` | Remove any name containing this text |
| `--exclude-module PATH` | Remove a module and its descendants |
| `--kind ordinary\|panic\|ignored` | Compiler condition. I/O routing is learned at dispatch |
| `--include-ignored` | Also execute selected ignored tests |
| `--ignored` | Select and execute only ignored tests. Mutually exclusive with the previous option |
| `--shard I/N` | Stable, zero-based subset where `ItemId % N == I` and `0 ≤ I < N` |
| `--seed U64` | Deterministically permute the selected IDs. Zero is a valid seed. Without it, retain suite and compiler order |
| `--allow-empty` | Permit a globally empty selection or zero discovered targets. Does not permit a corrupt or zero-byte catalog |

```sh
rattle-test //examples/ledger:ledger_test -k pays -k refuses --exclude two_steps
rattle-test list //... --glob '*::tests::*' --exclude-module ledger::tests::receipts
rattle-test //examples/ledger:ledger_test --kind panic
rattle-test //examples/ledger:ledger_test --ignored
```

By default ignored cases appear as `ignored` and never start. `--kind ignored`
selects them for inspection without overriding that policy. The compiler
drops a combined panic expectation on ignored tests. Explicit execution
uses ordinary return semantics and emits a warning.

A fixed catalog, filters, shard and seed reproduce the **planned order**.
Concurrent completion order, retries after another case fails, and OS
scheduling can change. Use `-j 1` for a serial reproduction. The plan is
sorted by suite label before shuffling. No duration history affects shards.

## Execution

| Option | Default and limits |
| --- | --- |
| `-j N`, `--jobs N` | 1–256 logical tests. Default up to eight, taking CPU affinity and container quota into account |
| `--timeout SEC` | Per attempt, including plain-to-I/O dispatch. 0.001–86,400. Default suite timeout or 60 |
| `--grace SEC` | Time from TERM to KILL, 0–10. Default 0.2 |
| `--memory-mib N` | Per-process virtual address space cap. 0 inherits the OS limit. Maximum 1,048,576 |
| `--output-limit BYTES` | Retain 1–16,777,216 bytes per process per stream. Default 65,536 |
| `--retries N` | 0–100 extra attempts, default zero. An attempt always starts with the plain program |
| `--replay-case NAME` | `run` only. Narrow an unsharded, single-suite selection to this full name. Run it even if ignored, with one job and no state update. A missing match fails even with `--allow-empty` |
| `-x`, `--fail-fast` | Stop admitting new tests after a terminal failure. Drain active cases, including an in-flight I/O redirect, without more retries |
| `--fail-flaky` | A test passing only after a retry fails the run |
| `--show-output` | Also show passing cases' logs. Combine with normal or verbose output |
| `--state FILE` | Override the local failure index |
| `--no-state` | Leave the index untouched. Use for isolated reproductions and CI |
| `--from FILE` | `rerun` only. Read a complete JSON report or a failure index |

The timeout covers monitor setup and the child's execution. A redirect
deducts the measured plain process duration and rounds the remaining
budget up to a millisecond. Host scheduling, cleanup and grace can increase
wall time. Each retry gets a fresh deadline. A timeout may be retried.
Invalid IDs, unavailable evidence and monitor errors are terminal.

On SIGINT, SIGTERM or SIGHUP the host stops admitting work, signals
supervisors and tries to write the interrupted report. The previous failure
index is retained. See [monitor guarantees](../guard/README.md) for limits.

### Failure history

A completed run with selected tests atomically replaces
`.rattle-test/last-failed.json`. Shards use `last-failed-I-of-N.json`.
The index holds failures, per-test errors, cases skipped by fail-fast and
strict flaky results. A clean completed selection clears that selection's
history. Partial `rerun` by filter or suite retains unselected entries,
including failures in suites outside the request. Use distinct `--state`
files for concurrent jobs. A new ordinary run starts a new history.

In a read-only checkout, pass `--no-state` or put `--state FILE` in a
writable directory. The CLI checks output directories before building.
With `rerun --no-state`, specify an existing index or report via `--from`
if you do not have the default index.

```sh
rattle-test //examples/failures:failures_test --json build/bad.json
rattle-test rerun --from build/bad.json -k balance
rattle-test rerun -j 1
```

Reruns explicitly select their previous identities, including ignored
tests. A replaced or missing identity is reported. Direct artifacts must be
supplied again with `--suite`. The tool never executes a command embedded
in a report. Treat reports as trusted project inputs before letting the CLI
infer Bazel labels. A mixed history can include both Bazel suites and
direct artifacts. Rerun those groups separately with explicit labels or
`--suite` arguments. Reading a large `--from` report loads the JSON
document into memory. Prefer the compact index for routine local reruns.

## Check and merge CI shards

```sh
suite=//examples/ledger:ledger_test
rattle-test list "$suite" --json plan.json
rattle-test "$suite" --shard 0/2 --seed 735 --no-state --json part-0.json
rattle-test "$suite" --shard 1/2 --seed 735 --no-state --json part-1.json
rattle-test merge --plan plan.json part-0.json part-1.json \
    --json combined.json --junit combined.xml --state failed-index.json
```

`--plan` requires a successful, nonempty, **unsharded** `list --json`.
Provide one completed `run --json` per shard in any order, including
empty shards. Use the same tool version, suites, filters and ignored
policy throughout. Worker runs must agree on the seed, limits, timeouts,
retry and failure policies. Job counts can differ. The listing can omit
the seed to keep compiler order in the combined report. If a listing
specifies a seed, all workers must use it.

The CLI checks catalog digests and Bazel configuration IDs. It compares
the SHA-256 of both test programs in the plan with every run, even for a
single shard. This catches an older set of workers that agree on the
catalog but used different code. These hashes describe files read before
launch. They do not cover runtime data or environment variables. Keep inputs
immutable during the job and use the same checkout throughout. Rattle checks
the filters, shard order, membership, unique coverage and whether
fail-fast skips were possible at each job limit. It reclassifies each attempt from
recorded process observations, including I/O redirects and panic messages.
Missing or inconsistent evidence fails with `shard_evidence` and exit 3.
This includes missing stderr required to justify an expected message.
An individual test's infrastructure error also gives exit 3, with that
case retained. A terminal test failure or a strict flaky result gives 1.

`merge` leaves local history alone by default. To let developers download
only the failed identities, add `--state failed-index.json`. A successful
reconciliation writes the compact index last, even when some tests failed.
An invalid partition leaves any previous index untouched. Use
the printed `rerun` command in the project checkout. It includes the
worker seed and per-case settings. The index stores identities only, so
when preparing a command by hand supply the same settings. For direct
suites also supply the matching `--suite` inputs.

The combined JSON records the plan and worker file hashes under `merge`,
plus each worker's duration and exit. Top-level `duration_ms` measures
the merge itself. `build` is null. Use `rerun --from combined.json` to
repeat failures. Keep the original build logs and worker reports. Trust the
source of these files. Reconciliation cannot authenticate a report, prove
execution, or reconstruct the timing of parallel completions. It reads a
whole worker report at a time and retains the combined case records.

## Reports

| Option | Meaning |
| --- | --- |
| `--json FILE` | [Version 1 JSON](report.schema.json). Use `-` for clean stdout |
| `--junit FILE` | JUnit XML, one case per logical test with attempt evidence |
| `-q`, `--quiet` | Suppress ordinary progress and passing logs |
| `-v`, `--verbose` | Show Bazel commands and process launches. Mutually exclusive with quiet |

Human progress and diagnostics go to stderr. Output files must be distinct
regular files. Conflicts with known inputs, executable files and symlinks
are refused. Rendering and fsync finish before publishing, with the failure
index last. Each rename is atomic. Several files are not a single filesystem
transaction. Argument errors or unusable report paths can prevent reporting.

`summary.discovered` counts catalogs' entries before filtering, `matched`
counts global matches, and `selected` counts this shard. `attempts` counts
logical attempts. `tests[].attempts[].processes[]` contains raw termination
kind, code, elapsed microseconds, peak RSS in KiB and captured streams.
A redirect can yield two processes in one attempt. `build` is null when
this invocation did not drive Bazel. `build.configuration_ids` records the
inspected configuration checksum for each target. Missing or different
build completions fail verification. `problem` describes lifecycle errors.
If complete panic stderr identifies a source file, the process record
also carries `location.file`, `location.line` and `location.column`.
JUnit copies the final process's file and line onto its testcase.
These are reported by the program and are never used to open files.

A truncated stream retains the head and tail with a gap marker. Invalid
UTF-8 also gets a Base64 field for the retained bytes. The run keeps at
most 64 MiB of captured raw stream bytes across all cases. It can replace
output from earlier clean returns to retain a later diagnostic, giving
stderr priority. `stdout_budget_omitted_bytes` or `stderr_budget_omitted_bytes`
records the extra loss. The corresponding `*_truncated` flag is true.
Text encoding,
report construction and process metadata require additional memory.
Matching a required panic message against truncated stderr is refused.
The terminal preview has an additional 65,536-character cap per stream.
If a diagnostic pipe is blocked, progress text may be dropped to keep
workers responsive. Use the report files for the retained output. A
cancelled stdout stream can contain a partial JSON document. Discard
that stream on interruption.

JUnit records ignored, listed and fail-fast skipped cases as skipped.
Infrastructure and cancellation are errors. An unsuccessful build or other
lifecycle problem adds a separate `rattle-test.lifecycle` diagnostic.
Successful `verify` has zero runtime tests.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Requested inspection, selection, verification, run or merge succeeded under its policy |
| 1 | At least one terminal test failure or strict flaky result |
| 2 | Invalid arguments or unusable failure index |
| 3 | Infrastructure, build deadline, protocol, cleanup or publication failure |
| 4 | Rattle source compilation failed |
| 5 | No matching targets, no global matches or no previous failures |
| 6 | Proof rejected or unsupported proof configuration |
| 129, 130, 143 | SIGHUP, SIGINT, SIGTERM respectively |

An empty shard of a nonempty global selection succeeds. With
`bazel test`, Bazel owns the outer exit status. The CLI distinguishes
compilation and proof failures from Bazel action evidence and compiler
diagnostics. Unrecognized failures default to infrastructure.

## Environment

`RATTLE_SOURCE` points to the outer upstream checkout. `BAZEL` selects the
launcher. Development overrides `RT_ENGINE` and `RT_GUARD` must name trusted
executables. Each test gets a private `TEST_TMPDIR` and `TMPDIR`, plus
`RT_TEST_ID`, `RT_TEST_NAME`, `RT_TEST_SUITE`, `RT_TEST_ATTEMPT` (one-based)
and `RT_TEST_SEED` (zero when unspecified).

Bazel's `TESTBRIDGE_TEST_ONLY` adds an outer substring or whole-name glob
filter. `TEST_SHARD_INDEX` and `TEST_TOTAL_SHARDS` must agree with an
explicit shard. The runner acknowledges `TEST_SHARD_STATUS_FILE` and
writes `XML_OUTPUT_FILE`. A Bazel filter may match no tests in a particular
target. Default local state writes are disabled inside `bazel test`.
