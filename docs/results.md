# Release checks and measurements · 验收与实测

[English](../README.md) · [简体中文](../README.zh-CN.md) · [Trust boundaries](verification.md) · [验证范围](verification.zh-CN.md)

Rattle Harness 0.1.0, [Rattle 3237c149][upstream], Bazel 9.3.1,
x86-64-v3 Linux. Counts in different rows overlap. A Bazel target may
contain many cases or only check a proof. The last three sections give
the commands, measurements and limits of this run.

下表各行有重叠，不能相加。一个 Bazel 目标可能含多条运行用例，也可能只检查证明。
以下结论针对上方固定版本。文末列出了复现命令和测量范围。

| Check · 检查 | Result · 结果 |
| --- | --- |
| Harness `scripts/test` | 13/13 Bazel targets, 312 Python tests, 3 additional supervisor stress tests · 13 个 Bazel 目标、312 项 Python 测试及 3 组进程压力测试通过 |
| Python environments · Python 环境 | 3.10.21, 3.12.3, 3.14.7. The first and last ran without root privileges · 首尾两个版本以普通用户运行 |
| CI split and merge · 分片与合并 | 31 + 33 cases, 63 passed, 1 ignored · 63 条通过，1 条忽略 |
| Direct runner comparison · 同一批产物对照 | 14 suites, 59 agreements, including 14 intentional failures and 3 ignored · 14 组共 59 条一致，含 14 条预设失败和 3 条忽略 |
| Upstream Bazel comparison · 上游对照 | 388/388 native tests passed, comprising 8 runtime, 289 theorem and 91 AnTT targets · 8 个运行目标、289 个库定理和 91 个 AnTT 测试 |
| Standalone Schedule · 调度规格 | 13 pinned statements, 21 modules, 2,826 items · 固定 13 条陈述，21 个模块，2,826 个条目 |
| Rattle engine · 执行引擎 | 50 pinned statements, 23 cache directories, 6,781 modules, 1,389,119 items · 固定 50 条陈述，23 个缓存目录、6,781 个模块和 1,389,119 个条目 |

## What was checked · 检查范围

The upstream bootstrap took 1 h 54 min 7 s here. Stage 1 used the
upstream bootstrap exceptions. Its 55 skipped paths and 11 stub records
for 10 paths matched the pinned lists. Stages 4 and 5 produced identical
compiler bytes. There is no theorem for the compiler itself. Stage 2 and
stage 5 produced the same Harness engine SHA-256 and AnTT kernel listing.

上游编译器自举耗时 1 小时 54 分 7 秒。首阶段使用上游明确列出的自举例外，
55 条跳过路径和 10 个文件的 11 条桩记录与基线一致。第 4、5 阶段的编译器
逐字节相同。编译器本身没有正确性定理。分别用第 2、5 阶段的编译器构建
Harness，引擎的 SHA-256 和双内核复核清单一致。

Both `new` and `proved` checked the [schedule](../verification/statements.json)
and the [engine](../verification/engine-statements.json). The checker prints
module counts for each kernel and a single item total for the shared inputs.
All selected statements reported no axiom dependencies. The engine cache allows
declarations of `Prim.Axiom.lem` and `Prim.Axiom.ac` and enables native
`nat`, `char` and `string`. Schedule enables `nat` only. The CLI, Linux
monitor, OS, compiler and build inputs remain in the trust boundary.
Separate negative tests changed a shard decision, accepted a timeout,
accepted invalid panic evidence, replayed a stale ticket or returned a
wrong merge verdict. The original contracts rejected all five changes.

双内核均复核了[调度基线](../verification/statements.json)和
[引擎基线](../verification/engine-statements.json)。检查器按内核列出各目录的模块数，
对同一批输入只输出一次条目总数。选中的陈述都报告无公理依赖。
引擎的依赖缓存允许声明 `Prim.Axiom.lem` 和 `Prim.Axiom.ac`，并使用
`nat`、`char`、`string` 原生扩展。独立调度规格只使用 `nat`。CLI、Linux
监控器、操作系统、编译器和构建输入仍需信任。测试分别修改了分片判定、
超时判定、panic 证据、旧票据重放和合并结果。原契约逐一拒绝这五种错误实现。

`scripts/benchmark.py --compare` checks 40 cases across 12 suites against
[the upstream runner][runner]. `tests/test_upstream.py` compares another
19 cases from the upstream `expectations` and `endings` fixtures, including
their checked-in reference output. The separate downstream Bazel module
checks native bindings, generated bindings, filters, ignored cases,
shards, a replay command and JUnit. The CI example ran locally in
independent workspaces with a third workspace for the merge.

`--compare` 使用同一份清单与普通、I/O 程序，逐条比对 12 个套件的 40 条用例。
另有 19 条来自上游 `expectations` 和 `endings`，还对照了其仓库中的预期输出。
独立的下游 Bazel 模块覆盖已有和新建目标、筛选、忽略、分片、复现与 JUnit。
CI 示例使用本地独立工作目录和第三个合并目录，未提交到托管 CI。

### Upstream scope · 上游项目范围

`tests/check_upstream.py` requires exit 6 for each unsupported mixed scope.
It keeps the entire inventory and passes only the explicitly selected
cohorts to the positive checks. It runs `bazel test --nocache_test_results`,
requires one successful native attempt per label and checks the launcher
digests from Bazel's event stream. It also compares every theorem file and
all eight catalog and executable triples with the artifacts used by the CLI.

脚本要求不支持的混合范围返回 6，保留完整清单，再显式指定可验证的目标。
上游 Bazel 禁用测试结果复用，每个标签必须恰好有一次成功测试。脚本核对
388 个启动脚本与构建事件中的摘要，再将定理文件和 8 组清单及程序与 CLI
实际使用的文件逐个比对。

| Scope · 范围 | Checked · 已检查 | Explicitly refused · 明确拒绝 |
| --- | --- | --- |
| Non-manual runtime targets · 非手动运行目标 | 8 of 77, 16 cases passed · 8 组共 16 条通过 | 69 targets with unsupported proof settings or dependencies · 69 个配置或依赖不满足条件 |
| Crate theorems, including manual · 含手动库定理 | 289 of 302, including 285 deferred checks, 12,152,382,301 bytes · 289 个，含 285 个延后证明 | 13 with foreign assumptions · 13 个涉及外部假设 |
| AnTT `_checked_test` | 91 of 92, plus 7 foundational libraries checked separately · 91 个测试，另核对 7 个基础库 | 1 requiring `Postulates.digit` · 1 个要求额外公理 |

A crate theorem covers its own crate. It cannot certify a test executable.
The seven additional libraries bring the AnTT library count to 98. They
are outside the 388 native test targets.

库定理只覆盖相应的 crate，不能用作可执行程序的判定。计入单独核对的
7 个基础库后，共检查 98 个 AnTT 库。这 7 个库不计入 388 个原生测试目标。

## Reproduce · 复现

For a single download, follow the [offline guide](offline.md). After
checking the archive and unpacking it, choose `full` for the Harness or
`upstream` to include the project comparison. The latter needs more
disk space. Both use the supplied stage 5 compiler.

下载完整包后，请按[离线说明](offline.md)校验并解包。`full` 检查 Harness 本身，
`upstream` 还会对照完整的上游项目清单。两者均使用随附的第 5 阶段编译器。
下面的命令会创建新目录。

```sh
RATTLE_MODEL_RUNS=1000 RATTLE_MATRIX_CASES=50000 bash check-bundle upstream release-check
```

For a source checkout, follow the [build guide](installation.md). Use a
clean checkout for Rattle itself. Its `rattle/user.bazelrc` applies to the
upstream comparison. Start in the Harness root. Regression tests include
deliberate failures, each with an expected outcome.

从源码复现请先按[安装指南](installation.zh-CN.md)准备工具链，在 Harness
根目录执行以下命令。上游比较使用干净的 Rattle 仓库和它自己的
`rattle/user.bazelrc`。测试包含预设失败，分类与退出码均符合预期才算通过。

```sh
export RATTLE_EVIDENCE="$(mktemp -d)"
RATTLE_MODEL_RUNS=1000 RATTLE_MATRIX_CASES=50000 scripts/test
scripts/sanitizers
python3 -B tests/stress_publish.py
python3 -B bazel/check_rules.py
python3 -B scripts/recheck.py --expect verification/engine-statements.json \
  --log "$RATTLE_EVIDENCE/engine.listing"
python3 -B tests/check_upstream.py "$RATTLE_EVIDENCE/upstream"
```

For independent schema validation, install `jsonschema` with Draft 2020-12
support in your development environment. It checks JSON records, attempts,
shard membership, durations and paired JUnit totals. It is a development
dependency. The installed CLI only uses Python's standard library.

独立检查报告需要支持 Draft 2020-12 的 `jsonschema`。脚本还核对尝试次数、
分片归属、耗时和配对的 JUnit 汇总。CLI 只使用 Python 标准库。

```sh
python3 -B tests/check_reports.py "$RATTLE_EVIDENCE"
python3 -B tests/check_reports.py "$RATTLE_EVIDENCE/upstream/reports"
```

## Timing · 性能

![Harness 0.1.0 with four jobs compared with the upstream shell runner on the same tiny tests.](assets/benchmarks.svg)

The dashed line marks the upstream time for each row. Shorter bars
mean less time. The table below includes the other worker counts.

虚线对应各行上游运行器的耗时，条形越短耗时越少。下表还列出其他并行度的测量值。

Linux 5.10, AMD EPYC 9654, Python 3.12.3. The container had a CPU quota
equivalent to 32 cores and 112 GiB RAM. Each series used CPU affinity
0–31. Entries are median wall times in seconds after one warm-up per
command. Runner order rotates each round. Timing includes CLI startup,
process creation, collection and optional JSON serialization. Build and
proof time is separate. Every sample, including warm-up, checks the
reported case count and exit code.

容器限额为 32 个 CPU 核和 112 GiB 内存，绑定 CPU 0–31。下表是墙钟秒数的中位数，
每种命令先预热一次，轮换执行顺序。计时覆盖命令启动、进程创建、结果收集和
可选 JSON 编码。编译与证明单独计时。每次执行均核对用例数量和退出码，预热也一样。

| Workload · 负载 | Runs · 轮数 | Build · 构建 | Upstream · 上游 | -j 1 | -j 4 | -j 8 | -j 16 | + JSON |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| tiny × 32 | 7 | 4.67 | 0.032 | 0.089 | 0.080 | 0.079 | — | 0.077 |
| tiny × 256 | 7 | 5.31 | 0.299 | 0.326 | 0.195 | 0.199 | — | 0.199 |
| tiny × 4,096 | 5 | 37.24 | 4.720 | 4.285 | 2.182 | 2.189 | 2.278 | 2.371 |
| tiny × 16,384 | 3 | 43.60 | 19.283 | 16.739 | 8.219 | 8.421 | 8.455 | 9.024 |
| ledger × 1,024 | 5 | 8.68 | 2.280 | 2.250 | 0.650 | 0.589 | 0.604 | 0.614 |
| C × 10,000 | 3 | — | — | 11.368 | 5.031 | 5.003 | — | 5.250 |

`tiny` uses one assertion per test over a total Rattle function.
`ledger` checks `debit` against checked subtraction for a distinct
1,024 × 1,024 block per test, 1,073,741,824 pairs per run. The final
series uses a synthetic C protocol peer to isolate process overhead.
For Rattle rows, the upstream shell runner and the Harness use identical
catalogs and executables. The JSON column uses the largest job count in
that row. Machine contention and cache state can affect these results.

`tiny` 用一条断言检查带全函数契约的 Rattle 函数。`ledger` 每条用例遍历不同的
1,024 × 1,024 个输入组合，对照 `debit` 和标准库的检查减法。整组每轮核对
1,073,741,824 对输入。末行使用合成 C 进程测量调度开销。所有 Rattle 组均给
上游脚本与 Harness 传入完全相同的清单和执行文件。JSON 列采用该行最高并行度。
共享机器上的其他负载和缓存会影响结果。

One target with 16,384 cases failed to build. The compiler reported the
AnTT step or memory limit for the generated `main` at `plain.rt:18`.
No runtime result exists for that target. The 16,384 row uses four
independently checked targets with 4,096 distinct cases each. The Harness
accepts the four suites in one invocation. The upstream script accepts
one at a time, so this row sums the four sequential wall and CPU times
and takes the maximum of their peak RSS values. No proof budgets changed.
Use `--real 16384 --suites 1` to try the single-target build.

单个包含 16,384 条用例的目标在编译时失败。编译器指出 `plain.rt:18` 生成的
`main` 触及 AnTT 步数或内存上限，该目标没有运行成绩。表中 16,384 一行采用
4 个分别完成证明检查的目标，每个目标含 4,096 条互不重复的用例。Harness 一次接收
4 个套件。上游脚本每次只接收一个套件，因此对 4 次串行执行的墙钟时间和 CPU 时间
分别求和，取最高的 RSS 峰值。证明预算保持不变。可用 `--real 16384 --suites 1`
尝试复现单目标构建。

For 32 very short tests the upstream script finished in 32 ms. The
Harness took 79 ms at eight jobs. At 256 tests the four-job run already
finished sooner. For 4,096 tests the ratio of upstream time to four-job
time was 2.16. At 16,384 tests across four suites, four jobs brought
wall time from 19.28 s to 8.22 s. For the ledger the ratio was 3.87
at eight jobs. Sixteen jobs
did not improve on those times. At 4,096 tests the median
peak RSS was 30.6 MiB at four jobs and 3.5 MiB upstream. For fast
iteration, select a single case. For a full suite, start with the
default of up to eight jobs and measure on your own worker.

32 条极短测试中，上游脚本仅用 32 毫秒，Harness 开 8 个执行槽用了 79 毫秒。
到 256 条时，4 槽运行已经更快。4,096 条时，上游脚本耗时是 4 槽运行的 2.16 倍。
4 个套件共 16,384 条用例时，4 槽运行把 19.28 秒缩短至 8.22 秒。
账本负载中，上游耗时是 8 槽的 3.87 倍。这几组加到 16 槽都没有继续提速。
4,096 条时，4 槽运行的峰值 RSS 中位数为 30.6 MiB，上游为 3.5 MiB。
日常调试可用单例复现。整组运行建议先用默认的最多 8 槽，再在实际执行机上测量。

Run on an otherwise idle worker. Adapt `taskset` to the CPUs allowed by
your host. `--out` records every sample, the source and program digests
for Rattle tests and Linux `wait4` resource measurements. Peak RSS is
the largest individual child peak across the observed tree. It cannot
describe the whole tree's simultaneous consumption.

请在空闲执行机上运行，根据 CPU 亲和性调整 `taskset`。原始 JSON 包含逐次测量值、
Rattle 源码及产物摘要和 `wait4` 资源数据。这里的峰值 RSS 表示单个进程的最高峰，
无法反映整棵进程树的同时占用。

```sh
bench=$(mktemp -d)
taskset -c 0-31 scripts/benchmark.py --real 32 --jobs 1 4 8 --repeat 7 \
  --out "$bench/real32.json"
taskset -c 0-31 scripts/benchmark.py --real 256 --jobs 1 4 8 --repeat 7 \
  --out "$bench/real256.json"
taskset -c 0-31 scripts/benchmark.py --real 4096 --jobs 1 4 8 16 --repeat 5 \
  --out "$bench/real4096.json"
taskset -c 0-31 scripts/benchmark.py --real 1024 --workload ledger --jobs 1 4 8 16 --repeat 5 \
  --out "$bench/ledger1024.json"
taskset -c 0-31 scripts/benchmark.py --stress 10000 --jobs 1 4 8 --repeat 3 \
  --out "$bench/stress10000.json"
taskset -c 0-31 scripts/benchmark.py --real 16384 --suites 4 --jobs 1 4 8 16 --repeat 3 \
  --out "$bench/real16384.json"
```

## Stress and recovery · 压力与恢复

With `RATTLE_MODEL_RUNS=1000` the independent model checks 1,000 live
schedules and 1,000 offline reviews. The four-case fail-fast check covers
all 256 outcome strings at each of four concurrency limits. The Linux
monitor tests include 120 four-process families, orphan adoption, separate
sessions, timeouts, interruption, descriptor exhaustion and bounded binary
output. All 26 guard tests run with UBSan. The two monitor address-space
tests cannot accommodate the ASan shadow mapping. The other 24 also run
with ASan. One descriptor exhaustion test disables leak detection.

独立模型核对了 1,000 条实时调度轨迹和 1,000 条离线复核轨迹。四用例快速失败检查
在四种并行度下分别穷举 256 种结果串。监控测试覆盖 120 组四进程家族、孤儿收养、
脱离会话、超时、中断、描述符耗尽和二进制输出限额。UBSan 覆盖 26 项监控器测试。
其中两项地址空间上限低于 ASan 自身所需，另外 24 项还运行 ASan。
描述符耗尽用例单独关闭了泄漏检测。

`tests/test_matrix.py` used four concurrent workers with four slots each.
The 50,000 synthetic cases produced 51,437 attempts and 54,932 test
processes, with 45,169 passes, 1,697 ignored, 2,334 flaky and 800 final
failures. An incomplete shard set was refused. After enabling the fixture
fix, reruns from the report and compact index each ran exactly those 800
IDs with no failures.

合成压力测试使用四个并行分片，每个分片四个执行槽。50,000 条用例产生
51,437 次尝试、54,932 个测试进程。45,169 条通过、1,697 条忽略、2,334 条
重试后通过、800 条最终失败。缺少分片时合并被拒绝。模拟修复后，从完整报告和
精简索引重跑均只执行了这 800 个 ID，全部通过。

Sampling the CLI every 20 ms gave a maximum of 5 direct children,
19 descriptors and 51.0 MiB resident high-water mark per worker.
The CLI used 161.5 MiB at merge. The combined report occupied
36,490,306 bytes. Rerunning from it peaked at 163.7 MiB.
Rerunning from the 64,972-byte index peaked at 33.1 MiB.
These are observations of the host process alone, with no hard memory
guarantee. Prefer the index when you only need the failed identities.

每 20 毫秒对 CLI 采样。单个工作节点最多观测到 5 个直接子进程、
19 个文件描述符，宿主的常驻内存高水位最高为 51.0 MiB。
合并时为 161.5 MiB。合并报告有 36,490,306 字节，
从它重跑的宿主高水位为 163.7 MiB。使用 64,972 字节的失败索引时
为 33.1 MiB。这些数据只覆盖宿主本身，不能作为内存上限。
只需重跑时，建议保留精简索引。

`tests/stress_publish.py` starts tracing after creating 64 MiB of NUL
payloads and streams each encoding into a counting sink. Peak extra
Python heap excludes the preexisting report, system allocations and
kernel buffers. This experiment measures encoding space only.

`tests/stress_publish.py` 先生成 64 MiB 的 NUL 字节，再开启 Python 堆跟踪。
下表仅反映流式编码的额外分配，排除了已有报告、系统分配和内核缓冲区。

| Cases × bytes · 条数 × 每条字节 | Format · 格式 | Encoded bytes · 编码字节 | Extra heap peak · 额外堆峰值 |
| --- | --- | ---: | ---: |
| 1,024 × 65,536 | JSON | 403,124,399 | 199,667 B |
| 1,024 × 65,536 | JUnit | 402,949,296 | 412,076 B |
| 4 × 16,777,216 | JSON | 402,655,352 | 199,605 B |
| 4 × 16,777,216 | JUnit | 402,654,588 | 397,190 B |

[upstream]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[runner]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/run_tests.sh
