# Bazel 集成

[English](bazel.md) · [安装](installation.zh-CN.md) · [上游协议](protocol.zh-CN.md) · [验证边界](verification.zh-CN.md)

需要 Bazel 的动作缓存、沙箱、分片和 XML 上报时使用 `bazel test`。
跨目标列举、定位失败和按上次结果重跑时使用 `rattle-test`。
二者都复用编译器产生的测试清单和普通、I/O 两个程序。

构建前，可在源码根目录运行 `python3 -IB host/rattle-test targets //...`
查看目标配置。[macOS](installation.zh-CN.md#查看-bazel-项目配置) 也支持这条命令。
`bazel run //:rattle-test` 会构建原生程序及引擎，需要 Linux。

## 先用账本示例检查环境

按[安装指南](installation.zh-CN.md)准备完整的上游仓库、匹配的编译器和
Bazel 9.3.1。在 Harness 根目录执行以下命令。首次运行还需要检查逻辑库和
标准库，之后的运行可复用可信缓存。

```sh
bazel build //:rattle-test
bazel run //:rattle-test -- list //examples/ledger:ledger_test
bazel test --nocache_test_results //examples/ledger:ledger_test
bazel test --test_filter='*::writes_paid_amount' //examples/ledger:ledger_test
bazel test --test_arg=--ignored //examples/ledger:ledger_test
find bazel-testlogs/examples/ledger/ledger_test -name test.xml
```

如果在 `user.bazelrc` 里把上游模块位置改成了 `/opt/rattle/rattle`，还要设置
`export RATTLE_SOURCE=/opt/rattle`，方便安装和打包时读取配套源码及许可。

`--batch` 模式会在命令结束前锁定 Bazel 输出目录。此时可以直接用已安装的
CLI，也可以先生成启动脚本，等 Bazel 释放锁后再执行脚本中的查询。

```sh
mkdir -p build
bazel --batch run --script_path="$PWD/build/list-ledger" //:rattle-test -- list //examples/ledger:ledger_test
build/list-ledger
```

[账本](../examples/ledger/src/lib.rt)有 7 个用例，默认运行 6 个，目标使用
两个分片。`writes_paid_amount` 通过 I/O 程序请求向标准输出写入
`paid 9` 和换行符，并检查 7 个字节是否全部写入。被忽略的用例会把一百多万
组输入逐一与 `checked_sub` 对照。

## 接入已有 Rattle 项目

保留项目已有的 Rust 工具链及校验和配置。在根 `MODULE.bazel` 中声明依赖，
按实际位置调整路径。已经存在的依赖不必重复声明。只有根模块的
[本地覆盖规则][overrides]生效。

```starlark
bazel_dep(name = "rattle")
bazel_dep(name = "rattle_harness")
local_path_override(module_name = "rattle", path = "../rattle/rattle")
local_path_override(module_name = "rattle_harness", path = "../rattle-harness")
```

若已有 `rattle_test(name = "ledger_test", …)`，在同一个包的 BUILD 文件中加入

```starlark
load("@rattle_harness//bazel:defs.bzl", "rattle_harness_test")

rattle_harness_test(
    name = "ledger_ci",
    crate = ":ledger",
    native_test = ":ledger_test",
    args = ["--jobs", "2", "--timeout", "5"],
    shard_count = 2,
    size = "small",
)
```

`crate` 指向原始的 `rattle_library` 或 `rattle_binary`，不要加 `.tests` 后缀。
`native_test` 让新目标沿用原来两个程序的构建选项。它们及测试 crate
都要对封装规则所在的包可见。原目标依旧可用，同时选择新旧目标会运行两次。
迁移后可给旧目标加 `tags = ["manual"]`。请在新目标上明确设置运行参数、
数据和环境变量。

没有原生测试目标时，省略 `native_test` 即可。宏会创建标记为
`rattle-harness-internal` 的手动上游目标，避免默认发现时重复执行。
[兼容性示例](../examples/upstream/BUILD.bazel)包含六个已有上游目标和一个
带测试的上游可执行 crate。需要一个全新项目时，可直接运行下游检查。

```sh
python3 -B bazel/check_rules.py --rattle ../rattle/rattle
bazel test //examples/upstream:compatibility
```

## 筛选、分片和资源上限

| 目标 | 参数 |
| --- | --- |
| 名称包含子串 | `--test_filter=pays_in_full` |
| 完整路径 glob | `--test_filter='ledger::tests::receipts::*'` |
| 显示通过项输出 | `--test_arg=--show-output` |
| 单次尝试限时两秒 | `--test_arg=--timeout --test_arg=2` |
| 每个分片最多两个并发用例 | `--test_arg=--jobs --test_arg=2` |
| 本机关闭分片 | `--test_sharding_strategy=disabled` |
| 强制重新执行测试 | `--nocache_test_results` |

复现单个失败时，复制测试日志里的 `reproduce` 命令。该命令关闭分片和
测试结果缓存，通过 `--test_arg=--replay-case` 收窄目标 `args` 里已有的
多条 `--exact`，只用一个执行槽，即使原来指定了 `--state` 也不会改写
失败索引。其他筛选条件依然有效，未匹配时复现会失败。

`TESTBRIDGE_TEST_ONLY` 对应的筛选与 CLI 条件取交集。`*` 可以跨越路径段，
`?` 匹配单个字节。每个分片只运行 ID 对 `TEST_TOTAL_SHARDS` 取余等于
`TEST_SHARD_INDEX` 的用例。即使当前分片为空，仍确认
`TEST_SHARD_STATUS_FILE`。让 Bazel 为每个分片分配 `XML_OUTPUT_FILE`，
避免多个进程同时写入同一报告。

Bazel 的 `timeout` 约束整个分片，CLI 的 `--timeout` 约束一次逻辑尝试，
含 I/O 转交。重试和清理也需要时间。多个分片可能同时执行，
`--local_test_jobs` 可限制本机并发执行的 Bazel 测试动作。Bazel 的
`flaky` 会重跑整个目标，需要单项重试时使用 Harness 的 `--retries`。

用 `data` 声明运行文件，`env` 指定环境，`env_inherit` 选择需继承的变量。
在 `TEST_TMPDIR` 下写入临时数据。[下游用例](../bazel/downstream.rt)
展示如何根据 `TEST_SRCDIR` 和 `TEST_WORKSPACE` 定位输入。
执行节点需要 Linux runfiles 目录树、`/bin/sh` 和 `python3`。

## 证明与构建产物

规则在分析阶段检查测试 crate、两个程序的源码根、依赖、处理器要求和证明
选项。选中的直接目标必须请求完整验证。额外公理、延后或省略证明、切片根
目标以及带外部代码的条件判定均会被拒绝。依赖库仍由上游的可达代码检查
机制负责。包装规则会转交引擎的验证动作，避免隐式依赖遗漏验证。

`bazel test` 要取得测试程序的判定产物才能启动，但独立的辅助验证可能和测试并行。
发布门禁应核对 Bazel 整体退出状态，单看测试 XML 不足以确认所有验证都已通过。
独立 CLI 会等待整轮构建成功，包括完整事件流、全局成功标记和验证动作，才开始运行。

CLI 还会比对 `cquery` 和目标完成事件里的配置摘要。Bazel 9 的 `cquery` 可能
继承 `.bazelrc` 中的 `test` 行。为兼容上游，两个不执行测试的命令都统一了
`--test_timeout`。其他只给 `test` 的配置仍可能导致 `proof_configuration`。
请把共同选项写在 `build` 行，把仅供 `bazel test` 使用的选项放入命名配置，
并排查实际配置差异。

如需导出三个文件，可增加 `rattle_suite` 输出组并保留验证动作。

```sh
bazel build --define=checked=off --run_validations --output_groups=+rattle_suite \
  --build_event_json_file=ledger.bep //examples/ledger:ledger_test
```

导出组不包含任意项目数据或环境变量。依赖这些条件时请使用原目标。
发布脚本按同一轮构建事件中的摘要检查复制出的文件。直接回放文件不构成
新的证明证据。详见 [Bazel 测试环境][env] 和 [上游构建规则][rules]。

[overrides]: https://bazel.build/rules/lib/globals/module#local_path_override
[env]: https://bazel.build/reference/test-encyclopedia
[rules]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/rules.bzl
