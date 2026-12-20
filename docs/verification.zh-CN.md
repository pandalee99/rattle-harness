# 验证结果能说明什么

[English](verification.md) · [测试协议](protocol.zh-CN.md) · [命令参考](cli.zh-CN.md) · [复现结果](results.md)

按交付物选择检查方式。`verify` 不启动运行时用例。单个分片可能没有用例，发布前要汇总完整的分片矩阵。

| 命令 | 成功的含义 | 需要信任的部分 |
| --- | --- | --- |
| `rattle-test verify //policy:policy` | 目标库和构建要求的证明已通过 | 固定版本的 Rattle、逻辑库、编译器、Bazel 动作及缓存 |
| `rattle-test verify @rattle//tests/rules:theorem` | 构建了指定 crate 的定理及上游验证动作，并核对指定文件非空 | 同一工具链和固定版本的 `ProofInfo`、`theorem_test` 规则 |
| `rattle-test verify //examples/ledger:ledger_test` | 被测 crate 和两个测试程序已按上游规则完成证明与构建 | 还包括编译器生成的测试清单和分发程序 |
| `rattle-test verify //verification:schedule` | 上游 `AnttCheck` 动作接受了调度库 | 上游规则、依赖、原生扩展和它允许的经典逻辑公理 |
| `rattle-test verify --antt examples/gate --show Gate.has-proof` | 在空缓存中完成源程序检查，两个内核分别复核生成项，并返回指定定义的陈述哈希 | AnTT 工具、原生扩展、项目文件和执行环境 |
| `rattle-test run LABEL` | 目标构建成功，并获得本次所选用例的运行结果 | 还包括已安装的调度器、宿主适配器、Linux 守护进程和测试协议 |
| `rattle-test run --suite …` | 提供的三份文件产生了记录中的运行结果 | 调用者需自行确认三份文件相互匹配以及它们的构建来源 |
| `rattle-test merge --plan …` | 每条判定有对应的进程证据，所有分片恰好覆盖给定计划一次 | 计划与节点报告的真实性。本次未重新观察测试或构建 |

要检查测试入口的 `requires io`，请验证**测试目标**。I/O 分发程序
调用测试时必须建立前置条件，只验证库没有这个调用义务。参见
[初始条件不可能满足的反例](../examples/invalid/io/src/lib.rt)。没有
I/O 用例时，编译器可以只生成一个空的占位文件。

## 契约和证明

[策略库](../policy/src/lib.rt)使用 Rattle 全函数。契约直接引用[结果规格](../policy/specs/Lib.antt)和[调度规格](../policy/specs/Schedule.antt)。后者同时通过相对符号链接作为 Bazel 独立证明库的源文件，避免两套公式发生偏差。

| 函数或定理 | 结论与前提 |
| --- | --- |
| `belongs`、`unique-shard`、`covers`、`valid-shard` | 分片数为正时，每个无符号 ID 恰好分配给一个有效分片。分片数为零时函数不选中任何 ID |
| `slots`、`no-overbooking`、`saturates` | 当前活跃数合法时，新增任务不会突破上限。允许继续且有足够候选任务时，空闲名额会全部分配 |
| `retry`、`in_budget`、`retry-progress`、`last-attempt` | 尝试次数从 1 起。每次允许的重试仍在预算内，剩余预算严格减少。停止后不再分配新用例或重试 |
| `on_exit`、`on_signal`、`on_panic` | 正常成功需要状态 50 且没有 panic 预期。只有真实 SIGILL 才可能满足 panic 预期。约束消息时还要求证据完整且匹配 |
| `valid_status`、`observe`、`accepted-observation` | 将终止观察和重试决策组合后，通过或重试后通过都要求合法状态编号及相应的退出或信号证据。超时、取消和监控器错误均不能产生这两种结果 |
| `decide`、`halt` | 通过或重试后通过都必须有预算内的成功观察。缺少必要证据及基础设施故障直接终止该用例。I/O 切换沿用本次尝试 |
| `advance`、`current-only`、`no-event-replay` | 每次接受的进程事件必须匹配当前尝试号和程序类型。新状态不能再次接受同一事件 |
| `initial-bound`、`advance-progress`、`retry-and-redirect` | 剩余步数是严格递减的自然数。最多重试 100 次时，初值最多 202。重试恰好增加一次尝试，转交只允许从普通程序进入同次尝试的 I/O 程序 |
| `exit_code`、`success-sound`、`success-complete` | 在给定的取消、基础设施、失败、不稳定和空选择标记下，只有成功条件全部成立才返回 0，条件成立时一定返回 0 |
| `merge_code`、`merge-success`、`merge-commutes`、`merge-associates` | 合并成功要求两边都成功。交换或重新分组不会改变结果 |
| `hex_pair`、`matches_module` | 合法的十六进制数字对按规格解码。模块匹配必须具备精确前缀、两个冒号和非空后代路径 |
| `aligned`、`fixed` | 对齐字节逐项相等或匹配问号通配符。定长片段还要求两边长度相等 |
| `header`、`matches_at` | 识别出的标记满足规定的字节格式和偏移范围。消息匹配成功时，相应位置确实存在全部预期字节 |

[Rattle 类型上的证明](../policy/proofs/Lib.antt)与可执行函数的契约由 Rattle 构建检查。[调度定理](../policy/specs/Schedule.antt)还可脱离编译器单独复核。独立定理只说明相应数学性质。要把性质连接到实际程序，还需要 Rattle 对 MIR 的检查和程序的最终判定。

[清单字节检查](../catalog/src/checks.rt)使用 Rattle 全函数。例如，搜索算法先提出候选偏移，`matches_at` 再对照原始字节核实。该契约覆盖候选位置的核对。搜索是否漏报、日志中选择哪一个标记、进程观察是否如实传递仍需依靠审查与差分测试。动态调度、解析和搜索代码使用 Rattle 的 Rust 方言。编译器为它们生成的程序和类型判定，与每个状态转换都符合功能规格的证明，保证范围不同。清单完整性、进程回收和整次运行终止也在这些局部定理之外。

采用默认的 `../rattle` 相邻目录结构时，下面的命令直接检查契约使用的
调度规格，并核对 13 个名称及内核列出的定义摘要。上游源码放在其他位置时，
可以设置 `RATTLE_SOURCE` 并运行 `scripts/check-schedule --both`。脚本先做
无缓存检查，再用 `verify --antt` 核对同一份已审阅基线。
Bazel 在自己的目录树中使用 `bazel-project.json`，两份项目文件只有挂载
路径不同。

```sh
rattle-test verify --antt verification --expect verification/statements.json
```

## Bazel 路径

CLI 请求默认产物和运行文件树输出组、`--run_validations` 和 `--define=checked=off`。按[固定版本的规则][checked]，`off` 禁用直接取用 `build/checked` 中的预打包结果，保留正常证明步骤。工具逐项比对 `cquery` 和目标完成事件中的配置摘要，缺失或不一致时报告 `proof_configuration`。随后从配置后的 runfiles 获取产物。失败时不切换到开发构建。`list` 也需要这一流程，第一次列举可能等待完整构建。

检查范围包括所选目标、对应测试 crate，以及适用时的普通和 I/O 测试程序。显式未证明、延后证明、仅部分证明、切片根目标、附加公理、依赖外部代码的条件判定以及未知规则都会被拒绝。传递依赖和系统库沿用上游规则。例如，上游可以只在程序判定时证明切片依赖中该程序实际可达的部分。目标定义、配置、工具链及缓存应来自可信环境。发布检查建议使用隔离且干净的输出目录，禁用不受控的远端缓存。

上游 [AnTT 构建脚本][antt-rule]可以复用已检查依赖的文件，默认允许 `Prim.Axiom.lem` 和 `Prim.Axiom.ac`。Harness 拒绝规则额外声明的公理。复核整批标准库及附加依赖，可能遇到单个调度定理并不需要的经典逻辑公理。下述独立路径不额外放行任何公理。

## 库定理

有些上游库配置了 `proves_on_build = False`。直接验证库或运行测试会拒绝这种配置。
可以通过上游 `theorem_test` 标签明确请求证明，也可以用 `verify --theorems`
选择一组定理。以下命令只检查指定包内的定理，包含标为 `manual` 的目标。

```sh
rattle-test targets --theorems @rattle//compiler/backend/abi/layout/tests:all
rattle-test verify --theorems @rattle//compiler/backend/abi/layout/tests:all --json layout.json
```

指定的 crate 必须要求完整证明，不能切片、附加公理或假定外部代码契约。
[上游规则](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/tests/defs.bzl#L85-L98)
直接请求 `ProofInfo.theorem` 和该配置的验证动作。CLI 构建这些产物，
核对 `test -s` 脚本内容、提供方声明、runfiles 和非空文件，不执行脚本。
SHA-256 用于辨认当次产物，独立内核复核需要另外进行。

共享库一般得到 `.typing` 产物，带测试的 `.tests` crate 得到 `.theorem`。
需要两者时请分别请求。验证一个库不会自动涵盖单独延后的测试定理、所有延后
证明的依赖或分发程序的最终类型与程序判定。运行测试仍要求两个分发程序通过原有检查。

## 独立双内核复核

使用[固定版本源码][upstream]和它指定的 Rust 工具链。在源码位于相邻目录时，可以直接执行以下步骤。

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
scripts/check-schedule --both
```

`--antt DIR` 需要项目根目录，其中包含 `antt-project.json` 和本地 `src/`。每次都为 `ANTT_CACHE_DIR` 分配独立的空目录，并使用绝对路径。`antt report` 检查项目自身的库和实际引用到的模块。单独检查文件时，缓存可能只包含导入项，故命令不接受单个文件。请确保执行期间源码、项目文件和挂载目录保持不变。

适配器核对库中确有通过的声明、每个模块都在本次检查并写出、没有证明空洞、复用声明、受信任的接口或报告的公理假设。它逐个对照本地和依赖模块清单与缓存文件，包含长模块名，并检查格式 98 文件头中的模块、所属库、内核构建标识以及当前源码的摘要。随后执行 `antt-core --kernel both`，核对两个内核检查的输入路径、模块数量和原生扩展。`--show` 接受完整的定义名。缺少定义、哈希或可识别的内核汇总都会导致失败。

`audit` 对象记录库名、本地通过的声明数量、总模块数、内核项数、内核构建标识和原生扩展。`native_answers` 是精化阶段记录的原生回答数，`native_items` 是复核时用过原生回答的内核项数，两者并非一一对应。调度定理使用 `nat` 原生扩展，Gate 示例不需要扩展。原生计算属于信任边界。请结合上游的[缓存说明][accepted]、[双内核复核说明][kernels]和[已知健全性问题][soundness]评估保证范围。

## 防止无意修改验收条件

[内核清单][shown]包含陈述所引用的定义。仅在证明体中用到的辅助引理
没有单独固定哈希。公理依赖汇总覆盖证明体及其依赖。

先审阅一次成功的 `--show` 报告，将它放在受保护的位置。后续 CI 用 `--expect FILE` 指定它。定理陈述只按名字引用依赖，单独比较该哈希可能漏掉定义变化。Harness 还核对原生扩展及 `content_sha256`。后者将内核输出中以 `-- content hash of ` 开头的所有行排序，保留重复行，每行末尾加 LF，按 UTF-8 编码后计算 SHA-256。

即使修改后的命题仍能证明，只要这些结果发生变化，命令就会返回 6 并记录 `proof_change`。它只覆盖内核列出的内容，不能据此判断源码、被请求定理的证明体、编译器或最终二进制是否一致。[调度定理基线](../verification/statements.json)采用精简的三字段格式。集成测试会同时核对其中的 13 个名称。改动基线应像改动契约一样经过独立审阅。

## 复核引擎的编译器生成证明

在源码根目录准备好固定版本的编译器和 `antt-core`，指定尚不存在的输出文件。请预留数分钟和足够内存。

```sh
mkdir -p build
python3 -B scripts/recheck.py --expect verification/engine-statements.json \
    --log build/engine.listing >build/recheck.json
```

脚本带验证动作构建 `//engine:rattle_core`，随后按依赖顺序将 23 个缓存目录交给 new 和 proved 内核。其中包括 Linux 逻辑、七个上游库、清单库和策略库的契约、定理与类型判定，以及引擎定理和程序判定。每个目录的两个内核检查数必须一致。脚本拒绝仅包含声明的文件，单独记录检查器识别出的内容相同的重复文件。

[引擎基线](../verification/engine-statements.json)固定 50 个陈述及内核列出的内容哈希总摘要，包括策略定理、所有决策函数、清单字节检查、引擎主要入口和 `Program.theorem`。遵循[上游复核流程][recheck]，完整依赖缓存中允许声明 `Prim.Axiom.lem` 和 `Prim.Axiom.ac`。**每个选中陈述的依赖摘要都必须明确报告 `axioms: none`。** `nat`、`char` 和 `string` 原生运算仍需信任。该检查读取生成项，同时将引擎和 `.verdict` 与构建事件中的摘要比对，未从证明独立重建机器码。

在相同工具链上运行 `scripts/check-release 解压目录`，可把准备好的离线仓库缓存作为第二个参数。脚本要求干净构建实际执行九组判定与发布动作，核对定理输入、判定及发布摘要，逐字节比对包中的引擎和示例程序。它还会核对监控器、示例清单及宿主脚本。不同的 C 编译器可能生成不同的监控器。此检查依赖可信的构建主机。

## 发布检查

1. 固定上游版本，审阅契约和依赖改动。Rattle [威胁模型][threat]明确区分前端、MIR 到机器码的证明和实际运行的编译器。上游自举会比较第 4、5 阶段的输出，编译器本身仍需信任。
2. 运行 `scripts/test` 和[下游 Bazel 检查](../bazel/check_rules.py)。反例测试会在临时副本中反转分片归属、反转消息匹配、重用旧尝试号、把超时改成通过或让失败被合并为成功，保留原始证明义务并要求编译器拒绝对应函数。
3. 保存构建日志、报告、哈希和工具版本。主动 `exit(50)`、误导性的 panic 输出和资源耗尽依然可能影响结果。见[协议限制](protocol.zh-CN.md)和[进程监控](../guard/README.md)。子进程与当前用户拥有相同权限，运行不受信任的程序请额外使用隔离环境。

[upstream]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[recheck]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bootstrap/recheck/recheck.sh
[checked]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/checked.bzl
[antt-rule]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/check_antt.sh
[threat]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/THREAT_MODEL_DETAILS.md
[accepted]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/docs/what-accepted-says.md
[kernels]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/docs/core-checker.md
[shown]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/crates/antt-core/src/shown.rs
[soundness]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/antt/docs/soundness-record.md
