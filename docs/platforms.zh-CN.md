# 平台支持

[English](platforms.md) · [安装](installation.zh-CN.md) · [命令参考](cli.zh-CN.md)

可以在 Mac 上检查 Bazel 目标，在 Linux 工作节点上运行测试，
再把节点生成的 JSON 文件带到 Windows 上查看。

| 任务 | 系统 | 依赖 |
| --- | --- | --- |
| 用 `show` 或单文件 `.pyz` 阅读器查看报告 | Linux、macOS、Windows | Python 3.9+ |
| 用 `bash check-bundle --verify-only full` 核对下载文件 | Linux、macOS | Bash 和 Python 3.9+ |
| 用 `targets` 检查配置后的目标 | Linux、macOS | Python 3.10+、Bazel 9.3.1、可信的工作区及其依赖 |
| 列举用例、运行、重跑、验证或合并 | x86-64-v3 Linux | Python 3.10+ 及该命令所需的[原生工具](installation.zh-CN.md) |

可直接从源码目录调用 `targets`。Bazel 按当前主机配置计算 `select()`。
即使本机显示 `eligible`，构建机上也可能失败。要获取实际测试名称，
请在构建机上调用 `list`，由它完成编译和证明检查后列出用例。

Linux 发行包要求 glibc 2.34 或更新版本。测试监控器依赖 Linux 进程组、
子进程托管机制和 `/proc`。固定版本的 Rattle 编译器生成 x86-64 程序。
在 Arm 主机上启动容器不会自动提供所需的指令集，使用虚拟机也需检查
客户机可见的 CPU 特性。远程运行方式见[命令参考](cli.zh-CN.md)。

## 0.2.0 的实测范围

| 环境 | Python | 检查内容 |
| --- | --- | --- |
| Ubuntu 24.04.3，glibc 2.39，x86-64 | 3.12.3 | 原生构建、AnTT、Bazel 测试、进程隔离、升级和报告 |
| Ubuntu 22.04.5，glibc 2.35 | 3.10.12 | 已打包的 CLI 和证明工具 |
| Debian 12，glibc 2.36 | 3.11.16 | 已打包的 CLI 和证明工具 |
| Debian 13，glibc 2.41 | 3.13.15 | 已打包的 CLI 和证明工具 |
| Fedora 43，glibc 2.42 | 3.14.7 | 已打包的 CLI 和证明工具 |
| macOS 15.5，Apple 芯片 | 3.9.6、3.11.14 | 查看报告和核对下载，3.11 还执行了 Bazel 配置分析 |
| Wine 9 下的 Windows 版 CPython，AMD64 | 3.13.15 | 报告阅读器、标准输入和单文件包 |

另外四套 Linux 文件系统通过 PRoot 在同一台 x86-64 Linux 5.10 主机上运行，
覆盖了不同的用户空间，共用同一个内核。检查包括从 0.1.0 升级、账本分片、
只读工作目录、失败诊断，以及用两个 AnTT 内核复核 Gate 和 Schedule。
Wine 测试使用 Windows 版解释器。仓库的托管 CI 工作流另设了 Windows 任务。

在同一版 [Rattle][rattle] 上，macOS 和 Linux 对下面两组查询返回的标签、
判定和拒绝原因逐项一致。77 个测试目标中有 8 个满足配置要求，302 个定理目标
中有 289 个满足要求。两组均有目标被拒绝，因此两条命令都返回 6。
这些数据只反映配置检查的结果。

```sh
python3 -IB host/rattle-test targets @rattle//... --json tests.json
python3 -IB host/rattle-test targets --theorems @rattle//... --json theorems.json
```

要复现阅读器检查，在仓库根目录运行 `python3 -IB tests/test_show.py -v`。
Windows 下将 `python3` 换成 `py -3`。Linux 发行包的检查方式见
[离线使用](offline.md)和[验证范围](verification.zh-CN.md)。

[rattle]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
