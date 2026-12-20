# Contributing to Rattle Harness

Start with the smallest example that shows the behavior you want to
change. For a bug report, include `rattle-test --version`, the command,
what you expected and what happened. Remove private data from logs.
For sensitive reports, use the [security policy](SECURITY.md). Please
follow the [community guidelines](CODE_OF_CONDUCT.md).

The [build guide](docs/installation.md), [architecture](docs/architecture.md)
and [verification notes](docs/verification.md) describe the pinned tools.
The runner uses the Python 3.10 standard library. The standalone report
reader also supports Python 3.9. The Linux monitor needs a C11 compiler.

## Pick the smallest useful check

The report reader runs from a checkout with `python3 -IB tests/test_show.py`
or, on Windows, `py -3 -IB tests/test_show.py`. These additional checks
need a Unix shell and Python 3.10+, but no Rattle compiler.

```sh
python3 -B tests/test_host.py
python3 -B tests/test_tools.py
python3 -B tests/test_release.py
python3 -B tests/test_docs.py
python3 -B tests/test_publish.py
python3 -B tests/test_theorem.py
python3 -B tests/test_install.py
python3 -B tests/test_downloads.py
python3 -B tests/test_bundle.py
```

On x86-64 Linux, use the real supervisor to exercise cancellation, capture,
descriptor limits and child cleanup. These tests create short-lived process
trees and intentionally send signals. Use a dedicated development environment.

```sh
python3 -B tests/test_guard.py -v
python3 -B tests/test_faults.py -v
python3 -B tests/test_cleanup.py -v
python3 -B tests/stress_guard.py -v
python3 -B tests/stress_publish.py
scripts/sanitizers
```

The sanitizer script runs GCC's static analyzer and UBSan on the full guard
suite. It also runs ASan where the sanitizer itself can start. Two tests cap
the monitor's virtual memory below ASan's shadow mapping requirement.
The descriptor-exhaustion test leaves no handle for LeakSanitizer to read
`/proc`. It keeps address and undefined-behavior instrumentation. All three
cases still run unmodified in the regular and UBSan suites.

## Send a change

Keep a pull request focused on one behavior. Say which commands you ran
and which you could not run. Include a regression test for a fix. For a
change to the user interface, show a short before-and-after example.

Use `ruff check .` and `ruff format --check .` for Python modules and
Buildifier for Starlark. Keep Rattle contracts close to their functions.
Do not hand-edit proof baselines to silence a failing comparison.

The main guides are in English and Simplified Chinese. Short guides live
in `docs/i18n/`. Keep runnable examples aligned across languages. If you
add a guide, register it in `scripts/install` and link it from the
language chooser. `tests/test_docs.py` checks the installed copies too.

## Release checks

With the [pinned tools](docs/installation.md) and upstream checkout in place,
use the following release checks. The downstream test creates an independent
Bazel module. The first proof build can be expensive. Commands that write
reports should use a fresh output directory.

```sh
export RATTLE_EVIDENCE="$(mktemp -d)"
RATTLE_MODEL_RUNS=1000 scripts/test
python3 -B bazel/check_rules.py
scripts/benchmark.py --compare --real 256 --jobs 1 4 8 --repeat 5 \
  --out "$RATTLE_EVIDENCE/real.json"
scripts/benchmark.py --real 1024 --workload ledger --jobs 1 4 8 16 --repeat 5 \
  --out "$RATTLE_EVIDENCE/ledger-timing.json"
scripts/benchmark.py --stress 10000 --jobs 1 4 8 --repeat 3 \
  --out "$RATTLE_EVIDENCE/stress.json"
scripts/dist
```

For compiler or Bazel integration changes, run
`python3 -B tests/check_upstream.py "$RATTLE_EVIDENCE/upstream"` with a clean
upstream Git checkout. It builds hundreds of compiler proofs. Configure
that checkout's own `rattle/user.bazelrc` for the local machine. The check
records the blocked labels, verifies the supported targets and compares
the test programs, catalogs and theorem files with the runfiles from a
fresh `bazel test`. Keep generous disk space available for the proof caches.

* For a policy change, state the intended law in AnTT, connect it to a
  total Rattle function and add a regression that breaks the implementation
  while retaining the law. Never change an expectation just to get a pass.
* For a protocol change, exercise a real upstream example and a malformed
  frame. Keep evidence of the original process outcome across retries,
  cancellations and reporting failures. Compare unchanged test programs
  with the upstream shell runner.
* For a report change, update the [JSON Schema](docs/report.schema.json),
  both CLI guides and the tests for atomic publication. Preserve existing
  fields when possible. A breaking change needs a new schema version.
* For a build rule change, use a new target or a clean Bazel output base
  to expose accidental dependencies on previous build products.
* Keep generated reports, local Bazel options and toolchain binaries out
  of commits. Review logs for test data, environment details and paths
  before sharing them. State the tools, commands and known limitations.

## 中文贡献指南

提交问题时请附上版本、命令、预期和实际结果。敏感内容请按
[安全说明](SECURITY.md)私下报告。维护阅读器可以先跑 `python3 -IB tests/test_show.py`。
构建和验证相关的改动见[安装](docs/installation.zh-CN.md)、[架构](docs/architecture.zh-CN.md)
和[验证边界](docs/verification.zh-CN.md)。上面的第一组命令不需要 Rattle
编译器。第二组在 Linux 上实际创建、取消并回收子进程。第三组用于完整
回归、独立的下游 Bazel 项目和发布检查。编译器或 Bazel 集成有改动时，
请在干净的上游 Git 检出上运行 `python3 -B tests/check_upstream.py "$RATTLE_EVIDENCE/upstream"`。
脚本记录无法验证的目标，并核对实际运行的程序、清单和定理文件。
上游仓库单独读取 `rattle/user.bazelrc`，需为数百个证明目标预留缓存空间。

策略变更应保留需要满足的性质。先写能暴露问题的测试，再连接契约与实现，
并让错误实现接受原契约的检验。涉及报告、协议或构建时，同步更新中英文
说明，保留与上游的对照结果。提交时注明实际运行过的命令、工具版本和限制。
请勿提交本地配置、二进制或可能包含业务数据的日志。
