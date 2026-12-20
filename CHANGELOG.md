# Changelog

## 0.2.0

### Added

* `targets` can inspect a trusted Bazel workspace on macOS without
  bootstrapping the compiler. Native commands check the configuration
  again on the Linux worker. See [platforms](docs/platforms.md).
* `rattle-test show` reads a saved JSON report with Python 3.9 or later.
  The reader works without Bazel or a native engine. It preserves the
  original exit code even if a filter hides the failing test. A single-file
  `.pyz` distribution runs the same reader without a checkout.
* `bash check-bundle --verify-only full` checks the seven downloads before
  you move them to a build machine. It reads the files without extracting
  them or running the programs inside.
* The [English](README.md) and [Chinese](README.zh-CN.md) guides now link
  to quick starts in Japanese, Korean, Spanish, French, German and Brazilian
  Portuguese. The examples include two reports from 0.1.0.

### Changed

* A repository-wide Bazel query works on case-insensitive filesystems
  where `scripts/build` could be mistaken for a BUILD file.
* The offline kit builder compares the packaged sources, scripts and
  installed documentation with the checkout. It refuses a stale archive
  even when that archive has a matching checksum.
* `scripts/check-schedule` looks for each AnTT tool independently. Explicit
  `ANTT` and `ANTT_CORE` paths take priority over `PATH` and local builds.
  A failed build stops the check.
* The launcher can locate its modules under Python's isolated mode and
  when `PYTHONSAFEPATH` is set.
* A read-only failure history directory is diagnosed before building.
  Use `--no-state` or point `--state` at a writable location.

### Compatibility

The JSON report remains at [schema 1](docs/report.schema.json).
The RTH1 protocol, Rattle compiler revision and proof baselines are
unchanged. Native test execution and proof checking require x86-64-v3 Linux.

## 0.1.0

Initial release with the Rattle scheduler and verdict policy, AnTT checks,
Linux process monitor, Bazel rules, failure reruns and sharded JSON and
JUnit reports. See [measurements and test scope](docs/results.md).
