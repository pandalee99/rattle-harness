<img align="right" src="docs/assets/mark.svg" width="64" height="64" alt="">

# Rattle Harness

[English](README.md) | **简体中文** | [日本語](docs/i18n/README.ja.md) | [한국어](docs/i18n/README.ko.md) | [Español](docs/i18n/README.es.md) | [Français](docs/i18n/README.fr.md) | [Deutsch](docs/i18n/README.de.md) | [Português (Brasil)](docs/i18n/README.pt-BR.md)

**按名称运行一条 [Rattle][rattle] 测试，修好后只重跑失败项。**
`rattle-test` 直接使用 Bazel 项目里已有的 `#[test]` 函数和 `rattle_test` 目标。
也可以单独检查库的 AnTT 证明。

Bazel 完成构建和证明检查后，[Rattle 引擎](engine/src/run.rt)调度每次测试，
每次都在独立进程中运行。报告会区分证明失败、断言失败、返回 `Err`、意外 panic 和超时。
在 CI 上可以把用例分给多台机器，合并结果后导出 JSON 和 JUnit XML。

[下载 v0.2.0](https://github.com/pandalee99/rattle-harness/releases/tag/v0.2.0) | [安装](docs/installation.zh-CN.md) | [平台支持](docs/platforms.zh-CN.md) | [命令参考](docs/cli.zh-CN.md) | [Bazel](docs/bazel.zh-CN.md) | [CI](examples/ci/README.md) | [验证](docs/verification.zh-CN.md)

## 先看一次失败

在仓库根目录运行下面的命令。Linux 和 macOS 用 `python3`，
Windows 可换成 `py -3`。只需 Python 3.9 或更高版本，无需编译器或第三方包。

```sh
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

```text
panicked at examples/failures/src/lib.rt:7:5:
assertion `left == right` failed
  left: Some(9)
 right: Some(8)
```

[第 7 行的断言](examples/failures/src/lib.rt#L7)故意写错了。
`show` 读取已保存的报告，保留原退出码，这里是 **1**。
筛选只改变显示范围。想看通过的例子，换用 `examples/reports/ledger.json` 和 `--all`。

在没有源码的电脑上查 CI 结果，只需带上[单文件阅读器](docs/installation.zh-CN.md)
和 JSON 报告。

## 跑一遍账本测试

实际执行测试和检查证明需要 **x86-64-v3 Linux** 和 Python 3.10+。
已有 `rattle-test-0.2.0-linux-x86_64.tar.gz` 的读者可以按
[安装指南](docs/installation.zh-CN.md)校验并解包，在解包目录运行 `demo/run`。
演示使用预编译程序，本次运行无法确认其证明。

从源码构建需要 Bazel 9.3.1 和完整的 [Rattle 3237c149][rattle]。
把上游仓库和编译器放在 `../rattle`。如果还需要自举编译器，
先运行 `scripts/bootstrap`，首次自举可能需要几小时。

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

[账本示例](examples/ledger/src/lib.rt)共有七条测试。默认运行六条，
其中一条预期发生 panic，另一条把收据 `paid 9` 写入标准输出。
第七条遍历一百多万组金额，需单独选择。

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

## 接入自己的项目

[安装命令行工具](docs/installation.zh-CN.md)后，在项目根目录运行
`rattle-test targets //...`。它会检查各测试目标的证明设置，无需编译。
如果某个目标不符合要求，命令会说明原因并返回 6。
用 Mac 开发时，可以先[从源码检查目标](docs/installation.zh-CN.md#查看-bazel-项目配置)，
再把构建交给 Linux。

```sh
rattle-test run //... --seed 735 --retries 1 --fail-flaky
rattle-test rerun
```

修复失败后再执行第二条命令。重跑前会核对保存的 ID 和测试全名。
重试才通过的用例标记为 `flaky`，加上 `--fail-flaky` 后仍会让任务失败。

## 在 CI 上分片

![七条账本用例按 ID 奇偶分成两片，合并结果为六条通过、一条忽略。](docs/assets/shards.svg)

圆点下方是测试 ID 的末四位十六进制数，空心点是被忽略的用例。
先保存一份未分片的 `list` 作为计划。[CI 示例](examples/ci/README.md)展示了
如何运行两片，再用 `merge` 检查遗漏、错分和重复。如果交给 Bazel 分片，
请使用 [`rattle_harness_test`](docs/bazel.zh-CN.md)。

## 并行在什么时候划算？

![32、256 和 4,096 条短测试的耗时中位数，单位为秒。条形越短，执行越快。](docs/assets/benchmarks.svg)

在限额为 32 核的执行机上跑 32 条短测试，Harness 开四个执行槽耗时
80 毫秒，上游脚本只用 32 毫秒。增加到 4,096 条后，双方分别耗时
2.182 秒和 4.720 秒。这是 [0.1.0 的实测数据](docs/results.md)，
不含编译和证明时间。

## 证明覆盖了哪些判断？

[契约](policy/src/lib.rt)和 [AnTT 证明](policy/proofs/Lib.antt)覆盖分片归属、
重试决策、什么样的进程结果能判为通过等逻辑。编译器、Python 适配层、
[Linux 进程监控器](guard/README.md)和操作系统仍需信任。
进程隔离用于提高可靠性。运行不可信代码时请另设安全沙箱。
详见[协议限制](docs/protocol.zh-CN.md)和[验证说明](docs/verification.zh-CN.md)。

Rattle Harness 是面向 Rattle 研究预览版的独立项目，采用
[Apache-2.0](LICENSE) 许可。第三方署名见 [NOTICE](NOTICE)。

[架构](docs/architecture.zh-CN.md) | [参与贡献](CONTRIBUTING.md) | [安全问题](SECURITY.md) | [变更记录](CHANGELOG.md)

[rattle]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
