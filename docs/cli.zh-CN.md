# 命令参考

[English](cli.md) · [安装](installation.zh-CN.md) · [JSON Schema](report.schema.json) · [协议](protocol.zh-CN.md)

```text
rattle-test [run] [LABEL ...] [options]
rattle-test targets [LABEL ...] [--json FILE] [--junit FILE] [options]
rattle-test list [LABEL ...] [options]
rattle-test rerun [LABEL ...] [--from REPORT] [options]
rattle-test show REPORT [-k TEXT] [--all] [--show-output]
rattle-test merge --plan PLAN.json REPORT.json ... [--json FILE] [--junit FILE] [--state FILE] [-q]
rattle-test verify [LABEL ...] [options]
rattle-test verify --antt DIR [--show QUALIFIED_NAME ... | --expect FILE] [options]
```

用 `rattle-test --version` 查看版本，用 `rattle-test run --help` 查看单个命令的参数。多个目标标签应放在一起。通配符需要加引号，避免被 shell 提前展开。

| 命令 | 行为 |
| --- | --- |
| `run` | 默认命令。查询、构建和验证目标，读取编译器生成的清单，每次尝试启动新的普通进程，若请求 I/O 则再启动一个进程 |
| `targets` | 检查配置后的 Bazel 测试规则，列出阻止执行的证明设置。没有构建或证明动作 |
| `list` | 与运行时使用相同的发现和构建流程，不启动测试。列表写到标准输出，`--json -` 会将其改成 JSON |
| `rerun` | 载入失败记录，在最新构建中核对套件、64 位 ID 和全名，再重跑 |
| `show` | 从文件或标准输入读取报告，保留原退出码 |
| `merge` | 根据未分片计划逐一核对工作节点的报告，按计划顺序汇总。不会构建或启动测试，显式指定 `--state` 才写入失败索引 |
| `verify` | 检查测试构建、独立 AnTT 库、指定的 Rattle 库或二进制目标，也支持检查 crate 定理。不运行测试 |

## 阅读已保存的报告

`show` 可读其余命令生成的 schema 1 报告。在源码目录里只需 Python 3.9+，
无需原项目或编译器。Windows 用户可将 `python3` 换成 `py -3`。

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/ledger.json -k receipts --show-output
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance
```

第三条命令返回 1。筛选不改变退出码和总数。默认显示失败、不稳定和中断的用例、
`list` 列出的用例及受阻目标。`--all` 还显示通过、忽略的用例和符合要求的目标。
`-k TEXT` 或 `--filter TEXT` 按名称或套件匹配子串，区分大小写，也会选中通过的用例。
`--show-output` 展示当前所选用例的标准输出和标准错误。
查看合并报告时，`show` 还会列出未成功的分片。用 `--all` 查看各分片
选中的用例数和退出码。

在 Linux 上跑测试时，可以把报告保存在本机。将 `worker` 和 `project` 换成
SSH 目标和远程目录，并确保远程命令能从 `PATH` 找到 `rattle-test`。

```sh
ssh worker 'cd project && rattle-test run //... --json - --no-state' > run.json
python3 host/rattle-test show run.json
```

也可以用管道把 JSON 交给 `python3 host/rattle-test show -`。管道可能掩盖传输失败，
在 CI 中要另存工作节点的退出状态。阅读器检查展示所需的字段及汇总数量，
对无法读取或发现矛盾的输入返回 3。它不会执行报告中的命令或写失败索引。
如需检查分片覆盖和复核判定，请在 Linux 上使用 `merge`。两者都不能认证工作节点。

## 目标和构建

可以指定 `//service:payments_test` 或 `//service/...` 等 Bazel 模式。默认使用 `//...`。模式会发现 `rattle_test` 和 `rattle_harness_test`，`manual` 目标须显式指定。`verify` 还会发现上游 `antt_library` 检查对应的证明库。检查单个 Rattle 库或二进制程序时，请直接给出其标签。检查 AnTT 时可以使用库标签或自动生成的 `_test` 标签。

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

开发编译器时，`targets --theorems` 和 `verify --theorems` 只选择上游
`theorem_test`，**包含模式中的 manual 目标**。这适用于把耗时证明延后
执行的库。默认范围为 `//...`。组内有目标不受支持，整组就会失败。
可以缩小范围或指定标签。不带此选项的 `verify` 允许把定理标签和其他
目标一起写出。`--theorems` 与 `--antt` 不能同时使用。

报告的 `build.theorem_targets` 记录目标和配置后 crate 的对应关系。
验证成功时，`build.theorem_checks` 还会列出普通构建是否延后该证明、
产物短路径、字节数和 SHA-256。单个 crate 的定理不涵盖可执行程序的
判定或测试运行结果。[验证说明](verification.zh-CN.md#库定理)列出了具体范围。

CLI 调用 Bazel 查询目标，用默认输出组和验证动作执行完整构建，核对构建事件，再从配置后的 runfiles 提取清单和程序。运行时筛选不会减少构建期证明义务。受支持的目标配置见[验证说明](verification.zh-CN.md)。

| 选项 | 含义 |
| --- | --- |
| `--bazel PATH` | Bazel 启动器。默认读 `$BAZEL`，否则使用 `bazel` |
| `--build-timeout SEC` | 每次 Bazel 或证明工具调用的超时，0.001 到 86,400 秒，默认 1,800 秒 |
| `--suite LABEL LIST PLAIN IO` | 传入现成产物，可重复。不能和目标标签混用，`verify` 不接受该参数 |

直接传入产物表示使用者信任这些文件，本次没有构建和证明结论。`list` 只需清单即可显示用例，但仍需提供四个参数。若要用 `list --json` 生成可合并的计划，请同时提供两个可读取的程序。没有 I/O 用例时，编译器可能生成零字节的 I/O 占位文件。清单必须包含至少一条有效记录。请确认三份文件来自同一次构建。

```sh
rattle-test run --suite ledger demo/ledger.test-list demo/ledger-plain demo/ledger-io
```

独立 CLI 使用目标配置中的 `env` 和 runfiles，继承当前环境，并跨目标统一调度。需要 Bazel 的沙箱、目标 `args`、测试缓存、外层超时、环境策略或自动 `shard_count` 时请使用 `bazel test`。上游旧规则传给脚本的第一个纯数字参数会作为套件默认超时秒数。

`targets` 与 `list` 使用相同的测试目标范围和证明配置要求，完成查询及配置分析即停止。
报告按标签排序，`build.status` 为 `inspected`，`build.inspections` 给出
`eligible` 或 `blocked`，并为被拒绝的目标列出相关依赖和原因。有阻塞项时
返回 6，无目标返回 5。`-q` 只列出阻塞行，`--json -` 输出纯 JSON。
Bazel 分析本身失败时可能无法生成清单。配置允许继续不代表编译、证明或运行已经通过。

在 [macOS 或 Linux](platforms.zh-CN.md) 上可从源码运行
`python3 -IB host/rattle-test targets //...`。这一步检查当前主机上的 Bazel
配置，不要求特定 CPU 指令集。构建机上的 `select()` 可能走不同的分支。
原生命令会检查构建机的 CPU，并在构建前重新分析目标。

### 独立复核 AnTT 项目

```sh
rattle-test verify --antt examples/gate --show Gate.has-test --show Gate.has-proof --json gate.json
rattle-test verify --antt examples/gate --expect gate.json --json current.json
```

`--antt DIR` 接受包含 `antt-project.json` 和 `src/` 的项目目录。命令在独立的空缓存中检查本地库及其实际引用的依赖模块，再让 AnTT 的两个内核分别复核所有生成的项。该模式不接受 Bazel 标签、额外公理、证明空洞或受信任的接口。项目声明的原生扩展会启用并记入报告。

`--show` 要求指定的完整定义名存在，可重复传入。JSON 的 `audit` 字段记录陈述哈希、检查项数量和内核构建标识。请使用固定版本源码中的 `antt` 和 `antt-core`。工具依次查找 `ANTT` 和 `ANTT_CORE` 两个环境变量、`PATH` 和 `RATTLE_SOURCE`。详见[验证指南](verification.zh-CN.md)。

`--expect FILE` 将已审阅且成功的 `--show` 报告作为基线，核对相同的定义名、陈述哈希、内核列出的依赖哈希和原生扩展。差异会返回退出码 6。它和 `--show` 互斥。请将本次报告写到另一个文件，以保留基线。

## 筛选、排序和分片

同类正向条件取并集，不同类取交集，任一排除条件命中即剔除。区分大小写。

| 选项 | 含义 |
| --- | --- |
| `-k TEXT` 或 `--filter TEXT` | 完整路径中的子串 |
| `--exact NAME` | 完整路径，包含 crate 和中间模块 |
| `--module PATH` | 指定上层模块及其子模块，按 `::` 边界匹配 |
| `--glob PATTERN` | 匹配整个路径。`*` 表示任意个字节，`?` 表示一个字节，均可跨过 `::` |
| `--exclude TEXT` | 排除包含该子串的名称 |
| `--exclude-module PATH` | 排除模块及其子模块 |
| `--kind ordinary\|panic\|ignored` | 按清单条件筛选。是否需要 I/O 程序要到执行时才能确定 |
| `--include-ignored` | 也执行选中的忽略用例 |
| `--ignored` | 只选择并执行忽略用例，与上一选项互斥 |
| `--shard I/N` | 从零开始，选择满足 `ItemId % N == I` 的用例，要求 `0 ≤ I < N` |
| `--seed U64` | 用无符号 64 位种子打乱顺序。零是有效种子。不指定时保持套件和编译器的顺序 |
| `--allow-empty` | 允许没有目标或全局零匹配。仍会拒绝损坏或空白的清单 |

```sh
rattle-test //examples/ledger:ledger_test -k pays -k refuses --exclude two_steps
rattle-test list //... --glob '*::tests::*' --exclude-module ledger::tests::receipts
rattle-test //examples/ledger:ledger_test --kind panic
rattle-test //examples/ledger:ledger_test --ignored
```

默认情况下，忽略用例标为 `ignored`，不启动进程。`--kind ignored` 仅按条件筛选，显式执行请用 `--ignored`。上游编译器丢弃了忽略用例原本可能带有的 panic 预期，工具会提示这一点，并按普通返回处理。

相同清单、筛选、分片和种子可以复现**计划顺序**。并发完成顺序、发生失败后其余任务的重试次数和操作系统调度可能变化。单步复现建议用 `-j 1`。分片不依赖历史耗时，种子只影响顺序。

## 执行和资源限制

| 选项 | 默认值和范围 |
| --- | --- |
| `-j N` 或 `--jobs N` | 同时执行 1 到 256 个逻辑用例。默认最多 8 个，参考 CPU 亲和性和容器配额 |
| `--timeout SEC` | 每次尝试 0.001 到 86,400 秒，含 I/O 转发。默认使用套件值或 60 秒 |
| `--grace SEC` | 从 TERM 到 KILL 的宽限时间。0 到 10 秒，默认 0.2 秒 |
| `--memory-mib N` | 每进程虚拟地址空间上限。0 表示继承操作系统限制，最大 1,048,576 MiB |
| `--output-limit BYTES` | 每进程、每条输出流保留 1 到 16,777,216 字节，默认 65,536 |
| `--retries N` | 额外尝试 0 到 100 次，默认 0。每次从普通测试程序重新开始 |
| `--replay-case NAME` | 仅 `run`。在未分片的单个套件内按完整名称缩小现有选择。即使带忽略标记也会执行，使用单个执行槽，不改写索引。未匹配时即使有 `--allow-empty` 也会失败 |
| `-x` 或 `--fail-fast` | 确认最终失败后不再启动新用例。已经占用执行槽的用例可以完成 I/O 转发，不再重试 |
| `--fail-flaky` | 重试后通过的用例仍使本次运行失败 |
| `--show-output` | 显示通过用例的日志。可配合正常或详细输出 |
| `--state FILE` | 自定义失败索引 |
| `--no-state` | 不更新失败索引。适合单例复现或 CI |
| `--from FILE` | 仅 `rerun`。从完整 JSON 报告或失败索引读取身份 |

超时包括监护启动和子进程执行。转发到 I/O 程序时扣除普通程序已经消耗的时间，剩余时间向上取整到毫秒。主机调度、清理和宽限时间会增加实际墙钟耗时。每次重试都有完整预算。超时可以重试，ID 异常、必要证据缺失和监护失败不会重试。

收到 SIGINT、SIGTERM 或 SIGHUP 后，主机停止启动新用例，通知监护进程清理，尝试写出中断报告，并保留原失败索引。具体限制见[监护进程说明](../guard/README.md)。

### 重跑规则

有选中用例的完整运行会原子替换 `.rattle-test/last-failed.json`。分片使用 `last-failed-I-of-N.json`。索引包含失败、单例基础设施错误、因 fail-fast 未执行的用例和严格模式下的 flaky。普通运行会开启一份新历史，部分 `rerun` 会保留这次没选中的旧失败。并发作业请使用不同的 `--state` 路径。

在只读目录里运行时请加 `--no-state`，或用 `--state FILE` 指定可写位置。
CLI 在构建前检查输出目录。如果没有默认索引，用 `rerun --no-state` 时
可通过 `--from` 指定已有索引或报告。

```sh
rattle-test //examples/failures:failures_test --json build/bad.json
rattle-test rerun --from build/bad.json -k balance
rattle-test rerun -j 1
```

重跑会显式选中上次失败的身份，包括被忽略的测试。已选套件中缺失或更名的失败用例会报错。只重跑部分套件时，其他套件的失败记录会保留。手动产物需要重新提供 `--suite`，工具不会执行报告里保存的命令。允许 CLI 从报告推断 Bazel 目标前，请确认报告来源可信。

同一个历史索引可能同时包含 Bazel 目标和独立产物。请分两次显式指定目标标签或 `--suite`。`--from` 会将整份 JSON 读入内存，日常重跑推荐使用较小的失败索引。

## 核对并合并 CI 分片

```sh
suite=//examples/ledger:ledger_test
rattle-test list "$suite" --json plan.json
rattle-test "$suite" --shard 0/2 --seed 735 --no-state --json part-0.json
rattle-test "$suite" --shard 1/2 --seed 735 --no-state --json part-1.json
rattle-test merge --plan plan.json part-0.json part-1.json \
    --json combined.json --junit combined.xml --state failed-index.json
```

`--plan` 必须来自成功、非空、**未分片**的 `list --json`。每个分片都要提供一份完整的 `run --json`，包括空分片，顺序不限。计划和全部工作节点应使用相同工具版本、套件、筛选条件和忽略策略。各节点的种子、资源限制、超时、重试及失败策略须一致，并行度可以不同。计划可以不设种子，使合并结果保持编译器的清单顺序。若计划指定了种子，工作节点必须使用该种子。

工具检查清单摘要和 Bazel 配置标识，并对照计划核对每个节点两个测试程序的 SHA-256，包括只有一个分片的情况。这样可以识别全套节点都误用了旧程序、但用例名称未变的情况。摘要在启动前读取，无法覆盖运行时数据和环境变量。各节点应使用同一源码版本，执行时请勿改写文件。

Rattle 核心核对筛选条件、分片归属、顺序和完整性，检查各分片的并行上限能否产生所报的 fail-fast 跳过项，再依据每次尝试的进程事实重新判定，包括 I/O 转发和 panic 消息。证据缺失或自相矛盾会产生 `shard_evidence` 错误并返回 3。判定预期消息所需的标准错误缺失也属于这种情况。单例基础设施错误会保留该用例并返回 3，最终失败或严格模式下的 flaky 则返回 1。

合并报告中的 `merge` 包含计划和各节点输入文件的摘要，以及每个节点的耗时和退出码。顶层 `duration_ms` 是合并本身的耗时，`build` 为空。可用 `rerun --from combined.json` 重跑失败。请保留原始构建日志和分片报告，并确认其来源可信。离线检查无法认证报告、证明实际执行或还原并行完成时序。内存中会保留合并用例记录，并逐份读入完整的工作节点报告。

`merge` 默认不动本地历史。指定 `--state failed-index.json` 后，只要分片核对成功，就会在完整报告之后写入精简失败索引，包括有用例失败的情况。分片不完整或相互矛盾时保留旧索引。开发者可只下载索引，在项目中使用合并时给出的 `rerun` 命令。该提示带有种子和单例执行参数，索引本身只存身份，手写命令时需自行带上原参数。独立产物需要另行提供匹配的 `--suite` 参数。

## 报告

| 选项 | 含义 |
| --- | --- |
| `--json FILE` | 输出 [JSON v1](report.schema.json)。`-` 表示标准输出，只包含 JSON |
| `--junit FILE` | 输出 JUnit XML。每个逻辑用例对应一个节点，重试证据附在用例下 |
| `-q` 或 `--quiet` | 隐藏常规进度和通过用例的日志 |
| `-v` 或 `--verbose` | 显示 Bazel 命令和进程启动情况，与安静模式互斥 |

进度和诊断写到标准错误。各报告路径应相互独立。检测到和已知输入冲突、可执行文件或符号链接时拒绝写入。先完成所有文件的渲染和同步，再逐一原子替换，失败索引最后发布。跨文件发布不具备事务性。参数错误或报告路径不可用时可能无法输出报告。

标准错误管道长期阻塞时，部分进度文本可能省略。需要完整保留捕获范围内的内容时请使用报告文件。取消期间标准输出上已经写出的 JSON 片段无法撤回，应丢弃不完整的数据流。`build.configuration_ids` 记录每个目标经过审查的配置摘要，完成事件中的摘要缺失或不同会导致检查失败。

`summary.discovered` 表示清单条数，`matched` 表示全局匹配数，`selected` 表示当前分片中的条数。`attempts` 统计逻辑尝试次数。`tests[].attempts[].processes[]` 保存真实终止类型、编号、微秒耗时、峰值 RSS（KiB）和日志。一次 I/O 尝试可以有两个进程。`build` 为空表示本次没有由 CLI 驱动 Bazel。`problem` 描述运行级错误。

日志截断时保留首尾并标记缺口。非法 UTF-8 还会提供已保留字节的 Base64 字段。整个运行最多保留 64 MiB 原始日志字节，文本编码、报告生成和进程元数据另占内存。空间不足时可用较晚的失败诊断替换先前正常返回的输出，优先保留标准错误。额外省略量由 `stdout_budget_omitted_bytes` 或 `stderr_budget_omitted_bytes` 记录，相应的 `*_truncated` 为真。需要匹配 panic 消息而标准错误已截断时，工具会拒绝判定通过。终端每条流额外限制为 65,536 个预览字符。

JUnit 把忽略、仅列举和因 fail-fast 跳过的用例标为 skipped。基础设施故障和取消标为 error。构建等运行级问题会增加一条 `rattle-test.lifecycle` 诊断。成功执行 `verify` 时运行用例数为零。

如果完整的 panic 标记给出了源码位置，进程记录还会包括 `location.file`、`location.line` 和 `location.column`。JUnit 会在 testcase 上保留最后一个进程报告的文件名与行号。这些信息由被测程序提供，工具不会据此打开文件。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 根据选定策略，配置检查、列举、验证、运行或合并成功 |
| 1 | 存在最终测试失败或严格模式下的 flaky |
| 2 | 参数错误，或失败索引不可用 |
| 3 | 基础设施、构建超时、协议、清理或报告发布错误 |
| 4 | Rattle 源码编译失败 |
| 5 | 没有匹配目标、全局没有匹配用例，或没有旧失败 |
| 6 | 证明被拒绝，或目标所用的证明配置不受支持 |
| 129、130、143 | 分别对应 SIGHUP、SIGINT、SIGTERM |

全局有匹配但当前分片为空时允许成功。`bazel test` 的外层退出码由 Bazel 决定。CLI 结合 Bazel 动作证据和编译器诊断区分编译与证明失败，无法识别的构建故障归入基础设施错误。

## 环境变量

`RATTLE_SOURCE` 指向外层上游仓库，`BAZEL` 指定启动器。开发时设置的 `RT_ENGINE` 与 `RT_GUARD` 必须指向可信程序。每个测试都有独立的 `TEST_TMPDIR` 和 `TMPDIR`，同时提供 `RT_TEST_ID`、`RT_TEST_NAME`、`RT_TEST_SUITE`、从 1 开始的 `RT_TEST_ATTEMPT` 和 `RT_TEST_SEED`（未指定时为 0）。

Bazel 的 `TESTBRIDGE_TEST_ONLY` 会作为额外的子串或完整通配符筛选条件。`TEST_SHARD_INDEX` 和 `TEST_TOTAL_SHARDS` 必须与显式分片一致。工具会更新 `TEST_SHARD_STATUS_FILE` 并写入 `XML_OUTPUT_FILE`。在 Bazel 的全局筛选下，单个目标可以没有匹配用例。`bazel test` 中默认不写本地失败索引。
