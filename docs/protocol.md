# Rattle test protocol

[中文](protocol.zh-CN.md) · [CLI](cli.md) · [Verification](verification.md)

The runner consumes the artifacts produced by the upstream
[`rattle_test` rule][rule]. The protocol here follows Rattle commit
[`3237c149`][commit]. The compiler resolves `cfg`, test-only dependencies,
module boundaries and macro expansions. The runner never scans source code
for attributes.

## What a suite contains

| Artifact | Origin | Purpose |
| --- | --- | --- |
| Catalog | `CrateInfo.test_list` of `NAME.tests` | Ordered IDs, qualified names and expected outcomes |
| Plain executable | `TARGET_harness` | Tests without an I/O contract |
| I/O executable | `TARGET_io_harness` | Tests with I/O clauses, including initial log obligations |

Here `NAME` denotes the crate and `TARGET` the upstream test target. Dots
in the target name become underscores in the executable names. The I/O
executable can be an empty file when the compiler finds no I/O tests.
Building the complete test target also checks the I/O harness's obligations.
A catalog by itself carries no proof verdict.

Keep all three files from the same build. The interface has no handshake for
comparing source revisions. A missing ID is detectable, but swapped binaries
that happen to accept the same ID cannot be identified by this protocol.
Treat manually supplied artifacts, their build environment and their report
of termination as trusted inputs.

## Reading the catalog

The compiler's [`list_of` function][listing] writes one LF-terminated record
per test. These sample IDs illustrate the syntax.

```text
0aa123456789abcd maths::addition
0aa123456789abce maths::slow::stress ignored
0aa123456789abcf maths::bounds::empty panics
0aa123456789abd0 maths::bounds::label panics 69730a2a
```

* The first field is a [64-bit item ID][item]. The compiler writes 16
  lowercase hex digits. The reader accepts 1–16 hex digits in either case.
  Signs, `0x` and separators are invalid. Keep this ID when dispatching.
* The second field is a crate-qualified path. Each component uses ASCII
  letters, digits and underscores, with no leading digit or lone underscore.
  Non-crate components can carry a raw identifier prefix such as `r#type`.
  Intermediate components can also be [compiler disambiguators][counted]
  such as `item-2` or [local blocks][blocks] such as `block-1`. A macro in
  a `#[cfg(test)]` block can generate a test under an [implementation][impl]
  or an [unnamed constant][owners]. For example, the compiler emits
  `paths::impl-Render-for-Point::draw::block-1::inner`. Reproduce all
  seven variants with `rattle-test list //tests/paths:paths_test`.
  `--module paths::unnamed-constant` excludes `unnamed-constant-2`.
* No condition means ordinary return. The only conditions are `ignored`
  and `panics`. The latter can have one even-length hex string. The last
  example means the four bytes `is`, LF and a literal `*`. An empty
  expectation accepts a panic without a printed message.
* Spaces and tabs separate fields. Surrounding horizontal whitespace is
  allowed. End every record with LF or CRLF. A lone CR at the end of the
  file is tolerated. Empty or unterminated records, embedded newlines,
  unknown fields, malformed hex and invalid paths are errors. A truncated
  final message must never silently become a shorter expectation.

The [resolver][resolver] represents `ignored` as a single outcome. It
discards the reason and any simultaneous `should_panic` expectation. When
explicitly running an ignored test, the runner can only require an ordinary
return. To test a combined expectation, remove `#[ignore]` and rebuild.

## Selecting names

Module selection starts with the crate and respects whole path components.
For `maths::bounds::empty`, both `maths` and `maths::bounds` select the
test. `bounds`, `maths::bound` and `maths::bounds::empty` do not name
enclosing modules.

A glob matches the entire name and is case-sensitive. `*` consumes zero or
more bytes, including `::`. `?` consumes exactly one byte. All other
characters are literal, including brackets, periods and backslashes.
Compiler identifiers are ASCII. For an API caller passing UTF-8, a
three-byte character needs three question marks. Quote patterns in a shell.

The matcher checks the anchored ends first, then chooses the earliest
nonoverlapping occurrence of each interior piece. Literal searches use
bounded short comparisons or Knuth–Morris–Pratt. Pieces mixing literals
and `?` use Shift-And with one state bit per pattern byte. This avoids
recursive wildcard expansion. For a mixed piece of length *m* the matcher
updates ⌈*m*/64⌉ machine words per input byte.

## Running a test

Pass the hexadecimal ID as the only argument after the executable name.
The compiler [converts a non-unit entry's return value][entry] with
`Termination::report`. The upstream [harness][harness] maps the resulting
status to the test protocol. Start with
the plain executable, provide EOF on stdin, and keep stderr separate from
stdout. Read the child's actual wait status.

| Observation | Meaning |
| --- | --- |
| Exited 50 | Successful return, or failure if a panic was required |
| Exited 51 | A failing return value, such as `Err` or a nonzero `u8` |
| Exited 52 from plain | Start the I/O executable with the same ID |
| Exited 52 from I/O | No executable recognizes this ID. Report an infrastructure failure. |
| Any other exit, including 0 | Unexpected exit. The harness never confirmed a successful return. |
| SIGILL | Rattle panic convention. Check the expected bytes when present. |
| SIGTRAP | Rattle resource trap, including stack or table exhaustion |
| Other signal | Process failure |

A redirect consumes neither a retry nor a second logical test. Ordinary
exit codes 132, 133 and 124 do not prove receipt of a signal or expiry of
a deadline. Only the supervisor knows when it cancelled a process or
enforced a timeout. Rattle's abort convention cannot distinguish an
arbitrary illegal instruction from a silent panic. This is one reason to
run trusted suites on the supported processor.

## Panic payload and assertion diagnostics

The upstream [shell runner][shell] searches bytes. Its payload extraction
has two important consequences. A filename mentioned by
`panicked at path:line:column:` cannot satisfy the expected message. An
earlier log line that happens to mention a panic does not supersede a
later line-initial panic.

1. Remove at most one final LF from stderr.
2. Prefer the last marker at the start of a line. A marker is
   `panicked: ` or `panicked at LOCATION:` followed by LF. The location
   stays on one line. If there is no line-initial marker, use the first
   embedded marker, as can happen after an unfinished write.
3. The payload is every byte after the marker. Search it for the exact
   expected bytes. NUL, LF, regex metacharacters and invalid UTF-8 have no
   special meaning. Only an unconstrained expectation may pass with no
   marker. A truncated capture cannot establish a constrained match.

The [default hook][hook] and [standard assertion functions][asserts] make
some failures identifiable. The payload prefixes `assertion failed: `,
`` assertion `left == right` failed `` and
`` assertion `left != right` failed `` support an assertion diagnosis.
This is a diagnostic convention. A custom hook, a user-supplied message
or the [silent core macros][silent] may leave only a panic signal.
Conversely, a panic can print assertion-shaped text. Neither a log line
alone nor an assertion prefix counts as a successful expected panic.

## Maintenance and verification

Run `bazel test //catalog:catalog_test` after changing this protocol.
The [library](../catalog/src/lib.rt) has no process, filesystem or FFI
dependency. Its `#[total]` byte decoder specifies the exact value and
failure cases in terms of the standard library's mathematical digit
function. The [tests](../catalog/src/tests.rt) also cover every pair of
input bytes, malformed paths, binary diagnostics, overlapping searches
and glob boundaries. This functional contract applies to one byte pair.
The complete parser, diagnostic interpretation and OS observations have
separate tests and trust assumptions.

[commit]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[rule]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/rules.bzl#L523
[listing]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/cli/rattle/src/testing.rt#L77
[item]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/base/src/item.rt#L25
[counted]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/types/src/full_name.rt#L48
[blocks]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/resolve/src/collect/blocks.rt
[impl]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/resolve/src/collect/impl_name.rt
[owners]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/resolve/src/collect.rt#L395-L403
[resolver]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/resolve/src/attributes.rt#L420-L445
[harness]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/harness/protocol.rt
[entry]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/typeck/src/checker/closures/entry.rt
[shell]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/run_tests.sh
[hook]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/panic/hook.rt
[asserts]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/rt.rt
[silent]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/core/src/macros.rt
