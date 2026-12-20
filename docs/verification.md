# What a successful check means

[中文](verification.zh-CN.md) · [Protocol](protocol.md) · [Reports](cli.md#reports) · [Results](results.md)

Choose the path that covers the artifact you plan to ship.

| Command | Evidence on success | Where trust begins |
| --- | --- | --- |
| `rattle-test verify //policy:policy` | The configured library and its proof checks built successfully | Pinned Rattle module, compiler, proof libraries, Bazel actions and caches |
| `rattle-test verify @rattle//tests/rules:theorem` | The named crate theorem and upstream validations built, and the designated file was nonempty | Same toolchain and the pinned `ProofInfo` and `theorem_test` rules |
| `rattle-test verify //examples/ledger:ledger_test` | The crate under test and its paired programs built with the upstream verdict rules | Same, including the compiler-generated test list and both dispatchers |
| `rattle-test verify //verification:schedule` | The upstream `AnttCheck` action accepted the AnTT library | Upstream rule, named dependencies, extensions and its base allowance for classical logic |
| `rattle-test verify --antt examples/gate --show Gate.has-proof` | Fresh elaboration and two checks of the finished terms, with a statement hash for the requested definition | AnTT tools, declared native extensions, project files and the machine |
| `rattle-test run LABEL` | A checked build followed by runtime observations for the selected cases | Also the installed scheduler, host adapter, Linux monitor, machine, environment and test protocol |
| `rattle-test run --suite …` | Runtime evidence for the provided files only | Caller supplies and vouches for the three matching files |
| `rattle-test merge --plan …` | Recorded attempts justify the reported outcomes and cover the plan exactly once | Authenticity of the plan and worker reports. No new observation of a test or build |

`verify` starts no runtime tests. A successful test run establishes only
what its cases observed. An empty shard can succeed, so inspect the whole
shard matrix. A passing flaky test is visible even when retries are allowed.

To check a test's initial `requires io`, verify its **test target**.
The I/O dispatcher has to establish that precondition when it calls
the test. The library alone has no obligation to make the call. See the
[impossible start](../examples/invalid/io/src/lib.rt) used by the negative
tests. If there are no I/O cases, the compiler can emit an empty placeholder.

## The contract boundary

The [policy crate](../policy/src/lib.rt) uses total Rattle functions.
Contracts refer directly to [specifications](../policy/specs/Lib.antt) and
[Schedule.antt](../policy/specs/Schedule.antt). The latter is also the source
of the standalone Bazel library via a relative link. There is only one copy
of the formulas.

| Decision or law | Scope |
| --- | --- |
| `belongs`, `unique-shard`, `covers`, `valid-shard` | For a positive shard count each unsigned ID belongs to exactly one in-range shard. A zero count selects nothing |
| `slots`, `no-overbooking`, `saturates` | A valid active count plus admissions fits the cap. An open pool fills when enough work is waiting |
| `retry`, `in_budget`, `retry-progress`, `last-attempt` | Attempts start at one. A permitted retry stays in budget and strictly decreases the remaining budget. A stopped pool admits no fresh work or retry |
| `on_exit`, `on_signal`, `on_panic` | A normal success requires exit 50 with no expected panic. Only SIGILL can satisfy a panic expectation. A constrained success needs complete matching evidence |
| `valid_status`, `observe`, `accepted-observation` | Combining an observed termination with the retry decision, an accepted or flaky result implies a valid code and the required exit or signal evidence. No timeout, cancellation or monitor error can yield either result |
| `decide`, `halt` | Accept and flaky require a passing observation within budget. Missing evidence and infrastructure errors are terminal. Redirects retain the current attempt |
| `advance`, `current-only`, `no-event-replay` | The ticket must match the attempt and plain or I/O route. The resulting ticket cannot consume the same event again |
| `initial-bound`, `advance-progress`, `retry-and-redirect` | Each valid step decreases a natural number initially at most 202 with 100 retries. A retry increments the attempt exactly once. A redirect moves from plain to I/O within the attempt |
| `exit_code`, `success-sound`, `success-complete` | Zero exactly when the supplied cancellation, infrastructure, failure, strict-flaky and empty flags allow success |
| `merge_code`, `merge-success`, `merge-commutes`, `merge-associates` | A zero aggregate requires two successes. Reordering or regrouping the inputs cannot change the result |
| `hex_pair`, `matches_module` | A valid pair decodes to the specified byte. A module match has the exact prefix, two colons and a nonempty descendant |
| `aligned`, `fixed` | Aligned pairs satisfy literal equality or a `?` wildcard. A fixed piece also requires equal lengths |
| `header`, `matches_at` | A recognized marker has the specified bytes and a bounded payload offset. A successful witness includes every expected byte at the given position |

The [proofs over the Rattle types](../policy/proofs/Lib.antt) and the
executable contracts are checked in the normal Rattle build. The
[standalone arithmetic laws](../policy/specs/Schedule.antt) can also be
checked before the compiler finishes bootstrapping. The two checks answer
different questions. A theorem about the remainder operation alone cannot
establish which machine instruction a program runs.

The [catalog checks](../catalog/src/checks.rt) are total Rattle functions.
For example, the search routine proposes an offset. `matches_at` checks
the candidate against the original bytes. This proves the local check,
leaving search completeness, marker selection and the source of those
bytes to review and differential tests. The dynamic scheduler, parser and
search code use Rattle's Rust dialect. Compiler-generated program and
typing judgments for that code have a different scope from a functional
specification for every state transition.

The Rattle engine owns the state machine, selection and interpretation
of observations. Theorems concern the named decisions and their input
assumptions. They do not prove that every catalog is complete, every match
is computed correctly, every child is reaped, every observer is honest or
every run terminates. Black-box and integration tests exercise these links.

## Bazel builds

The adapter requests the default product and runfiles output groups,
`--run_validations` and
`--define=checked=off`. In the pinned [upstream rules][checked], `off`
disables taking prepacked results from `build/checked`. It leaves checking
enabled. The adapter compares the `cquery` configuration checksum with each
successful target completion event. A missing or different checksum fails
with `proof_configuration`. It reads configured
runfiles and starts tests only after a successful build. It does not switch
to a development executable on failure. The same build policy applies to
`list`, so expect a first build to cost more than a cached listing.

The command checks the declared target, its test companion and both
programs when applicable. It rejects explicitly unproved, deferred,
partially proved or sliced roots, additional declared axioms, conditional
foreign binaries and unknown rule shapes. Transitive dependencies and
system libraries are governed by the upstream rules. For example, a
library may be sliced and have its reachable portion checked at a program
verdict. Source selection and build configuration must be trusted. Do not
treat a query over a repository you cannot trust as an attestation.

Bazel's [AnTT rule][antt-rule] reuses checked dependency files and allows
`Prim.Axiom.lem` and `Prim.Axiom.ac` by default. No extra rule axioms are
accepted here. Rechecking broad caches can reach those classical axioms
even when a particular theorem has no such dependency. The standalone
checker below passes no allowance for them. Use a trusted local build or a
fresh output base with trustworthy repositories, tools and caches when a
build verdict matters. Disable remote caches you do not control.

## Library theorems

Some upstream libraries set `proves_on_build = False`. Direct library
verification and ordinary test commands refuse this setting. To request
the actual proof, name an upstream `theorem_test` or select a pattern
with `verify --theorems`. For example, the following pair covers only
the theorem targets defined in the named package, including manual ones.

```sh
rattle-test targets --theorems @rattle//compiler/backend/abi/layout/tests:all
rattle-test verify --theorems @rattle//compiler/backend/abi/layout/tests:all --json layout.json
```

The named crate must request a complete unsliced proof with no added
axioms or foreign contracts. The [upstream rule](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/tests/defs.bzl#L85-L98)
requests `ProofInfo.theorem` and its configured validations. The CLI
builds those outputs and checks the rule's exact `test -s` launcher,
provider, runfiles and nonempty file without running shell code. It
records a SHA-256 of the file. This identifies the artifact from that
build. It is not an independent kernel check.

A shared library normally produces a `.typing` result. A `.tests`
crate produces a `.theorem` result. Request both targets when both
matter. Each has its own scope. An ordinary library theorem does not
establish a separate deferred test theorem, every deferred dependency,
or the final type and program verdict for a dispatcher. The runtime
commands still require both dispatchers to pass their original checks.

## Independent AnTT check

Use the exact [upstream revision][upstream]. To build the two tools from
a sibling checkout with the pinned Rust toolchain, run

```sh
export RATTLE_SOURCE="$(realpath ../rattle)"
(
    cd "$RATTLE_SOURCE/antt"
    cargo build --locked --release --target-dir target -p antt -p antt-core
)
export ANTT="$RATTLE_SOURCE/antt/target/release/antt"
export ANTT_CORE="$RATTLE_SOURCE/antt/target/release/antt-core"
rattle-test verify --antt examples/gate --show Gate.has-proof --show Gate.has-test --json gate.json
rattle-test verify --antt examples/gate --expect gate.json --json current.json
rattle-test verify --antt verification --expect verification/statements.json
scripts/check-schedule --both
```

The direct `verification` project uses mounts relative to the sibling
`../rattle` checkout. For another location use `scripts/check-schedule --both`
with `RATTLE_SOURCE`. The script performs an uncached check and then
checks the same reviewed baseline via `verify --antt`. Bazel stages
its imports in a different directory,
so it reads `bazel-project.json` with the same trust settings. Both
paths use the same scheduling specification.

For `--antt DIR` use a stable source tree with a regular project file and
a local `src/`. The command asks `antt report` for the whole source library
and the imports it actually reaches. A private absolute `ANTT_CACHE_DIR`
is created empty for each call. This avoids accepting previous results.
A single-file check can leave only its imports in that directory, which
is why file inputs are refused. Keep all files and mounts unchanged during
the run. Do not put an output where it can affect project sources.

The adapter requires an accepted library with declarations, fresh checked
module files and no holes, reused declarations, trusted interfaces or
reported assumptions. It reconciles the local and imported module lists
with the cache, including long names. Each checked file's format 98
header must match the recorded module, library, kernel build and the
digest of the current source. It then runs `antt-core --kernel both` on
that directory and reconciles the input paths, module counts and native
extensions. `--show` requests the
qualified name of a definition. A missing name, missing hash or unfamiliar
kernel summary fails the invocation. A statement hash covers the
elaborated proposition and refers to other items by name. It cannot
detect a change in the body of a referenced definition on its own.

For CI, review a successful `--show` report and store it in a protected
location. Use `--expect FILE` on subsequent runs. The CLI checks the same
names and compares their statement hashes, enabled native extensions and
`content_sha256`. This last digest covers every `-- content hash of `
line printed by `antt-core`, sorted with duplicates, encoded as UTF-8 with
LF after each line. The [upstream listing][shown] includes definitions
referenced by the statements. A helper used only inside the proof body
has no separate hash in this list. The axiom dependency summary, in
contrast, includes the proof body. A change yields `proof_change` and exit 6
even when the replacement checks successfully. It does not identify the
source, proof body of the requested theorem, compiler or executable.
Protect changes to the baseline with the same care as a contract change.
The [compact schedule baseline](../verification/statements.json) gives the
three required fields. The integration tests check all 13 names.

The `audit` section of the JSON records the library, number of admitted
local declarations, total modules and kernel items, kernel build,
native extensions and the requested hashes. `native_answers` counts
native answers recorded during elaboration. `native_items` counts
checked kernel items that took a native answer. One answer need not
correspond to one checked item. The standalone command permits named native
extensions configured by the project. Schedule uses `nat`. The Gate
example needs none. Native computations are part of the trusted base.

The check follows the [upstream guidance on fresh caches][accepted] and
[second-kernel checking][kernels]. Neither kernel authenticates a compiler,
resolves a project author's intentions or repairs an incorrect contract.
Consult the [AnTT soundness record][soundness] when deciding what assurance
is appropriate.

## Recheck the generated engine proof

From the source checkout, with the pinned compiler and `antt-core` available,
use a new listing filename. Allow several minutes and sufficient memory.

```sh
mkdir -p build
python3 -B scripts/recheck.py --expect verification/engine-statements.json \
    --log build/engine.listing >build/recheck.json
```

The script builds `//engine:rattle_core` with validations, then gives the
new and proved kernels 23 cache directories in dependency order. These span
the Linux logic, seven library crates, the catalog and policy contracts,
theorems and typing judgments, then the engine theorem and program verdict.
Both kernels must check the same module counts in each input. The script
rejects statement-only files. It records duplicate files with identical
items as reported by the checker.

The [engine baseline](../verification/engine-statements.json) pins 50
statements and the digest of the reported content hashes. These include
the policy laws, every decision function, catalog byte checks, the main
engine entry points and `Program.theorem`. The script follows the
[upstream recheck][recheck] in allowing declarations of `Prim.Axiom.lem`
and `Prim.Axiom.ac` in the broad caches. **Every selected statement must
report `axioms: none`.** Native `nat`, `char` and `string` operations remain
trusted. This check reads the generated terms. It also compares the built
engine and its `.verdict` with the recorded output digest. It does not
independently reconstruct the executable from the proof.

For a separate check of publication, run `scripts/check-release UNPACKED`
on the release toolchain, optionally with a prepared repository cache as a
second argument. A clean Bazel invocation must execute all nine verdicts
and their matching publish actions. The script checks the theorem inputs,
verdict and publication digests and compares the bundled engine and demo
programs with those outputs. It also compares the guard, catalog and host
scripts against the new build or checkout. A different C compiler can
change the guard. This is a reproducibility check on a trusted host.

## What to check before a release

1. Pin the toolchain and inspect the exact source changes in specifications,
   dependencies and test fixtures. Rattle's [threat model][threat] describes
   the unproved front end, trust in the running compiler and proof scope
   from MIR to machine code. The upstream bootstrap compares stages 4 and
   5 and explicitly builds a compiler outside the final program theorem.
2. Run `scripts/test` and [the downstream Bazel check](../bazel/check_rules.py).
   The negative tests change a copy of an implementation or a proof, retain
   the original obligations and require failure. They invert shard membership
   and panic evidence, reuse an old attempt number, classify a timeout as
   success and try to merge a failure into success. They also reject a silent
   proof tool and an extra explicit axiom.
3. Archive the reports, build logs, hashes and exact tool revisions.
   A test can call `exit(50)` early, write a misleading panic message, or
   exhaust resources. Check [protocol limits](protocol.md) and
   [monitor guarantees](../guard/README.md). Process isolation controls
   failures and cleanup. It grants the child the current user's privileges.
   Use a separate security boundary for untrusted code.

[upstream]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[recheck]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bootstrap/recheck/recheck.sh
[checked]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/checked.bzl
[antt-rule]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/check_antt.sh
[threat]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/THREAT_MODEL_DETAILS.md
[accepted]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/docs/what-accepted-says.md
[kernels]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/docs/core-checker.md
[shown]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/crates/antt-core/src/shown.rs
[soundness]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/docs/soundness-record.md
