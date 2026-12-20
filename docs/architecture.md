# Architecture

[中文](architecture.zh-CN.md) · [Protocol](protocol.md) · [Proof boundaries](verification.md) · [CLI](cli.md)

## Design decisions

A Rattle developer already has a compiler that discovers tests, separate
programs for two kinds of effects, and proof obligations that include test
code. The main missing pieces in the [serial shell runner][shell] are a
reusable plan, controlled parallel execution, repeatable failure handling
and diagnostic evidence for CI. The same compiled test should behave the
same way when run alone, in a large suite, and under Bazel.

| User need | Decision and reference |
| --- | --- |
| Run one test from a large project | Use full paths and substring filters familiar to [Cargo users](https://doc.rust-lang.org/cargo/commands/cargo-test.html). Ask the compiler for tests so macro expansion, `cfg(test)` and dependencies retain their meaning |
| Run isolated work concurrently | Reserve one logical slot across process launches, following the process-per-test approach of [cargo-nextest](https://nexte.st/docs/running/). Keep plain and I/O dispatch in that same slot |
| Investigate recent failures | Keep a small project-local index, inspired by [pytest's last-failed workflow](https://docs.pytest.org/en/stable/how-to/cache.html). Reject stale IDs and preserve failures outside a partial rerun |
| Use an existing build farm | Use [Bazel's test environment](https://bazel.build/reference/test-encyclopedia) for filters, shards and XML. Like [GoogleTest](https://google.github.io/googletest/advanced.html), keep listing, exclusions and ignored cases available separately |
| Know why a run failed | Preserve kernel observations separately from Rattle outcomes and final policy. Never infer SIGILL from a numeric exit status |

## Execution path

```mermaid
flowchart TB
  CLI["rattle-test"] --> B["Bazel query, build, BEP and cquery"]
  B --> A["Compiler catalog + plain and I/O programs"]
  Rule["bazel test"] --> A
  A --> H["Host adapter"]
  H -->|"RTH1 catalog and observation frames"| E["Rattle engine"]
  CI["Plan + CI shard reports"] --> M["merge"]
  M -->|"RTM1 inventory and observations"| E
  E --> C["Rattle catalog and panic parser"]
  E --> P["Rattle policy with AnTT contracts"]
  E -->|"plan, launches and decisions"| H
  H --> G["One rt-guard per process"]
  G --> T["Plain or I/O program with one ItemId"]
  T -->|"wait status and captured pipes"| G
  G -->|"bounded RHG1 frame"| H
  H --> R["Terminal, JSON, JUnit and failure index"]
  R -->|"Saved JSON"| S["show on a developer machine"]
```

| Source | Owns |
| --- | --- |
| [catalog/src](../catalog/src) | Strict catalog grammar, binary panic payloads, substring, glob and module matching |
| [engine/src/plan.rt](../engine/src/plan.rt) | Duplicate and stale identity detection, selector composition, sharding, stable permutation |
| [engine/src/run.rt](../engine/src/run.rt) | Slot ownership, typed observations, per-attempt state, fail-fast draining and completion counts |
| [engine/src/merge.rt](../engine/src/merge.rt), [host/merge.py](../host/merge.py) | Offline coverage and attempt replay in Rattle, with worker input validation and bounded report retention in Python |
| [policy/src](../policy/src) | Total, side-effect-free sharding, capacity, timeout-independent result policy, retries and admission decisions |
| [guard/guard.c](../guard/guard.c) | Linux process creation, deadlines, pipes, resource limits, wait status and cleanup |
| [host/builds.py](../host/builds.py) | Build graph, default proof configuration, completion evidence, runfiles and error classification |
| [host/runner.py](../host/runner.py), [host/processes.py](../host/processes.py) | Framing, transport deadlines, launching only requested slots and rejecting inconsistent evidence |
| [host/reports.py](../host/reports.py) | Text, structured output, terminal escaping, reproduction and state publication |
| [host/show.py](../host/show.py) | Read a single report without access to the build or native executables |
| [bazel/defs.bzl](../bazel/defs.bzl) | Native rule, validation propagation, upstream program reuse and downstream runfiles |

The OS adapter is intentionally separate. The pinned standard library
[exposes process exit and identity][process] but lacks a general child
process API. A C monitor can be audited and fault-tested without embedding
foreign calls and new axioms in the Rattle program. Python supplies
argument parsing, Bazel subprocesses, polling and standard JSON/XML support.
One long-lived Rattle executable makes decisions for the entire invocation.

### Reading a saved run

`show` stops at the report boundary. It shares the JSON decoder, terminal
escaping and summary consistency checks with the live runner. It keeps Linux
signal numbers as recorded, even on a machine with a different signal table.
The viewer reads the report into memory and treats paths and reproduction
commands as text. It never invokes the build, scheduler or monitor.
`merge` performs the stronger check. It replays the observations with the
Rattle engine against an independent plan.

## Discovery

`targets` stops at configured analysis. This command can run on macOS
without the Linux engine. [Tool supervision](../host/tools.py) uses
`waitid` with `WNOWAIT` to retain the Bazel client's process group ID
through cleanup. On 64-bit macOS, Python builds that lack `os.waitid`
use the system function through `ctypes`. This adapter is trusted host
code. Test processes always use the Linux monitor.

The source path resolves Bazel labels and queries rules and their direct
proof companions. It checks the upstream harness roots and dependencies.
Bazel then builds the requested targets, including their validations.
Execution requires command success, an overall successful `buildFinished`,
the final Build Event Protocol message, successful validations and a
successful target completion for every requested label. Each completion
must match the configuration checksum inspected by `cquery`. Configured
runfiles are obtained from `cquery`, relative to the execution root.
A stale `bazel-bin` symlink is never used to discover test programs.

An explicit `--suite` enters at the artifact boundary. It trusts the supplied
programs. The Bazel-native rule uses that boundary after Bazel itself has
built the dependencies. No private cache of compiler-generated catalogs
is maintained.

The engine reads the whole catalog before publishing a plan. Within a
suite, names and IDs must both be unique. Equal IDs in different suites
remain separate cases. An old failure must map to its original name and
ID in the same suite. Filters see the caller's global selection before the
shard predicate. The shard is an unsigned remainder of the compiler ID.
If requested, a seeded, deterministic permutation of IDs orders the
result. Sorting is stable for ties, including IDs shared across suites.

## Scheduler protocol

`RTH1` is a directional UTF-8 protocol over two private pipes. Fields are
tab separated and each frame ends with LF. Values containing arbitrary
bytes use lowercase hex. Test stdout and stderr never share this channel.
The host checks IDs against the original catalog before permitting a
launch. The [black-box protocol tests](../tests/test_rth.py) show complete
exchanges, including invalid ones.

| Direction | Frame | Purpose |
| --- | --- | --- |
| Host → engine | `RTH1 mode jobs retries fast strict ignored shard count seed empty rerun suites` | Start a session. Mode is `run` or `list` |
| Host → engine | `F key value`, `R suite id_and_name`, `T suite record`, `BEGIN` | Selectors, rerun constraints, then catalog records |
| Engine → host | `PLAN discovered matched selected`, `CASE index suite id name ignored panic hex` | Publish all selected identities. An ignored case can have an immediate `SKIP` |
| Engine → host | `RUN index attempt plain\|io`, `WAIT` | Launch or wait for one observation. The host cannot widen the pool |
| Host → engine | `E index attempt route kind code complete stderr_hex` | Deliver the observed result. Complete SIGILL diagnostics are the only payloads needed for matching |
| Engine → host | `OBS index outcome disposition [location_hex]` | Report the Rattle classification and whether to finish, retry or redirect. The optional location comes from the selected panic marker |
| Engine → host | `SKIP index reason`, `DONE code passed flaky failed errors ignored skipped cancelled` | Drain unstarted work and publish a reconciled summary |

A direct protocol client may send `STOP` at `WAIT`. Already active slots
then drain as cancelled. The CLI can receive a signal at *any* point,
including while writing the catalog or waiting for a stalled scheduler.
It stops admission immediately, cancels the monitors and records partial
evidence even if the scheduler cannot respond.

A plain status 52 requests the I/O program once. A second 52 is an unknown
ID. Redirects do not consume retries. A retry increments the attempt and
starts again at the plain program. Only a final failure starts fail-fast.
Already admitted work remains observable. No active slot may be reassigned
until it reaches a terminal state. The host reconciles counts, event identity,
route, transition order and necessary process evidence with the terminal
summary. A dead engine or malformed frame fails the run.

Every dispatched case starts with `Ticket::Plain(1)`. Both live execution
and offline review call [`policy::advance`](../policy/src/lib.rt) on every
observation. `Some(Io(n))` keeps the current attempt, `Some(Plain(n+1))`
retries, and `Some(Closed)` releases the slot. `None` means the event cannot
be consumed. The test must fail at the protocol boundary before it can
contribute a result. The [AnTT proof](../policy/proofs/Lib.antt) bounds
the number of valid events per case, including redirects.

## Checking a partition offline

`RTM1` is a second entry point to the same executable. It uses the same
framing, catalog grammar, process classifier, retry decisions and counters
as `RTH1`. Only `DONE` is returned. A malformed frame terminates the review.

| Input in order | Meaning |
| --- | --- |
| `RTM1 suites matched shards retries fast strict ignored seed filters` | Declare a nonempty plan, worker policy, seed or `-`, and selector count |
| `F key value` | Replay the same name, condition and exclusion predicates as in live discovery |
| `P suite record` | One catalog entry per planned test |
| `S shard selected exit jobs` | Begin a worker report with its actual concurrency cap. Each shard index must appear once |
| `C suite status attempts record` | Remove an identity from the pending set after checking its shard, name and expectations |
| `outcome E index attempt route kind code complete stderr_hex` | One claimed outcome and original event per process. A plain redirect must be followed by I/O within the same attempt |
| `END` | Require an empty pending set, matching totals and a consistent aggregate exit |

The plan is the coverage reference. The reader compares selectors, input
digests, target configurations, timing and counts. The engine checks
the stable order of each shard including equal IDs across suites. For
fail-fast, a shard must show a terminal cause. After removing ignored
cases, all skips must form a suffix following at least one full pool.
Every earlier test which would stop dispatch must have occupied a slot
when another case started. The engine checks this lower bound on
occupancy with the same `slots` function used by live dispatch. It
cannot infer the actual order of parallel events from a report, or detect
an omission shared by the plan and all workers. Workers and the plan
generator must be trusted. Review the original artifacts for provenance.

## Resources and diagnostics

A private temporary directory is created for each invocation of a test
program. Programs do not inherit the harness control pipes. Every
[monitor](../guard/README.md) is a Linux subreaper and supervises one
process group. It also reaps adopted descendants, including detached
children. The leader's exit and signal status remain distinct.

The host polls bounded control pipes and guard responses. Concurrent
response buffers can spill to temporary files. Logs have a per-stream
head/tail limit and a separate 64 MiB aggregate retention budget.
Structured reports and strings consume additional space. The in-memory
plan and case metadata grow with the catalog. A manifest record is limited
to 1 MiB. A stuck control exchange has a 60-second deadline, separate from
the test's own timeout. There is no arbitrary timeout on a healthy batch.

Control bytes in terminal output and XML are escaped. JSON preserves
valid text and carries retained invalid byte sequences as Base64. These
files can contain application data. Use a restricted artifacts directory.
When publication fails, a nonzero exit code is authoritative even if an
earlier file rename had completed.

[shell]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/run_tests.sh
[process]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/process.rt
