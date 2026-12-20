# 安装指南

[English](installation.md) · [快速入门](../README.zh-CN.md) · [命令参考](cli.zh-CN.md)

## 下载 0.2.0

* [快速入门 ZIP](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/rattle-harness-0.2.0-quickstart.zip)包含离线手册、示例报告、Linux 运行程序和 AnTT 工具。解压后打开 `guide.html`。
* [Linux 命令行程序](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/rattle-test-0.2.0-linux-x86_64.tar.gz)适合在已有项目里运行测试。构建 Bazel 目标还需要下文列出的工具链。
* [单文件阅读器](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/rattle-report-0.2.0.pyz)只需 Python，就能在本机查看 CI 报告。

运行下载的程序前，请对照[校验清单](https://github.com/pandalee99/rattle-harness/releases/download/v0.2.0/SHA256SUMS)核对文件。签名标签 `v0.2.0` 记录了清单的 SHA-256 摘要。
如需离线重建全部工具，可按本文末尾的步骤自行打包依赖。

## 在 macOS、Linux 或 Windows 上查看报告

在 Harness 源码根目录使用 Python 3.9 或更高版本打开示例报告。
macOS 或 Linux 用户运行

```sh
python3 host/rattle-test show examples/reports/ledger.json
```

Windows 用户运行

```powershell
py -3 host/rattle-test show examples/reports/ledger.json
```

把示例路径换成自己的 JSON 报告即可。`show` 会显示生成报告时使用的工具版本，
返回记录中的退出码。它只依赖 Python 标准库，不执行报告中的命令，也不复核证明。

没有源码时，可以使用单文件阅读器 `rattle-report-0.2.0.pyz`。
先按可信来源提供的 SHA-256 摘要校验文件，再将它和下载的报告放在一起。
阅读器接收 `show` 后面的参数，无需解包或安装。

```sh
python3 rattle-report-0.2.0.pyz run.json --all
```

```powershell
py -3 rattle-report-0.2.0.pyz run.json --all
```

要自己打包，可在源码根目录运行 `python3 -IB scripts/dist_reader.py`。
阅读器和校验文件会写入 `dist/`。

## 查看 Bazel 项目配置

在 Linux 或 macOS 上用 Python 3.10+ 和 Bazel 9.3.1 就能检查目标的证明设置。
要运行下面的示例，把 [Rattle 源码][upstream]放在 `../rattle`，也可以将
`RATTLE_SOURCE` 设为上游仓库的绝对路径。无需自举编译器。在 Harness 根目录执行

```sh
python3 -IB host/rattle-test targets //examples/... --json inventory.json
python3 -IB host/rattle-test show inventory.json --all
```

在自己的项目中，用 `host/rattle-test` 的绝对路径，把 `//examples/...`
换成该项目的目标模式。Bazel 会加载项目代码，首次运行还可能下载对应平台的
Rust 等工具，请在可信的工作区使用。Linux 缓存包不包含 macOS 工具链。
各命令的检查范围见[平台支持](platforms.zh-CN.md)。

## 在 Linux 上运行测试或复核证明

运行原生程序、用 Bazel 构建和检查 AnTT 证明都需要 **x86-64-v3 Linux**。
使用 Linux 虚拟机时，须确保虚拟机内能使用 v3 指令集。容器继承宿主机的
CPU 特性。也可以在兼容的远端机器上执行，再把报告拿到本机查看。

| 要做的事 | Linux 主机上的要求 |
| --- | --- |
| 试跑发布包或执行 `--suite` | 二进制运行包、glibc 2.34+、Python 3.10+、可写且允许运行程序的临时目录和可读的 `/proc` |
| 离线复核 Gate 和 Schedule | 运行包和[独立证明工具包](proof-tools.md) |
| 列举测试用例、构建或验证 Bazel 目标 | CLI、配套的 [Rattle 源码和编译器][upstream]、Bazel 9.3.1、GCC、GNU 工具及网络或已填充的 Bazel 缓存 |
| 从源码构建 CLI | Python 3.10+ 和上述 Bazel 工具链。监护程序所需的 libc 版本取决于本地 C 编译器 |
| 自举 Rattle 或自行构建证明工具 | Rustup、指定 Rust nightly 和 Cargo 依赖。自举还需要 musl 目标 |

Linux 监护程序使用 `signalfd`、子进程托管、进程组和 `/proc/thread-self/children`。
CLI 无需 pip 包、常驻服务或专用账号。完整离线构建需要 Python 3.11+。

## 检查发布文件

从存放归档和校验文件的目录开始。请通过可信渠道核对摘要，使用 `check-bundle`
前先审阅脚本。遇到校验失败请停止操作。

[离线包](offline.md)含七个归档、对应的校验文件、核查脚本和双语指南。
在 Linux 上解包并试跑示例。

```sh
sha256sum -c rattle-harness-0.2.0-offline-linux-x86_64.tar.sha256
tar -xf rattle-harness-0.2.0-offline-linux-x86_64.tar
cd rattle-harness-0.2.0-offline-linux-x86_64
sha256sum -c SHA256SUMS
bash check-bundle smoke
```

使用分装归档时，请把同一版本的 `check-bundle` 放在归档旁边。
源码中的脚本是 `scripts/check-bundle`。列出文件只需 Bash。若可用 `python3`
调用 Python 3.9+，在 Linux 以外的系统也能核对摘要。

```sh
bash check-bundle --list full
bash check-bundle --verify-only full
```

`--verify-only` 按各归档的 `.sha256` 文件核对摘要，不解压或执行包内程序，
无法认证来源。每一级均包含前面的检查。`smoke` 只需运行包和校验文件，
`proof` 另加证明工具包及校验文件，`full` 与 `upstream` 需要全部七组文件。

| 从哪一级开始需要 | 文件 | 用途 |
| --- | --- | --- |
| `smoke` | `rattle-test-0.2.0-linux-x86_64.tar.gz` | 安装 CLI，分两片运行账本示例，合并报告，核对 JSON 和 JUnit 计数，再执行被忽略的用例 |
| `proof` | `rattle-proof-tools-3237c149-linux-x86_64.tar.gz` | 用两个 AnTT 内核复核 Gate 和固定版本的 Schedule 库 |
| `full` | `rattle-upstream-3237c149.bundle` | 克隆上游仓库，核对提交和历史完整性 |
| `full` | `rattle-3237c149-linux-x86_64.tar.gz` | 提供配套的上游编译器 |
| `full` | `rattle-harness-0.2.0-src.tar.gz` | 提供 Harness 源码、测试和已审阅的证明 |
| `full` | `bazel-9.3.1-linux-x86_64.tar.gz` | 运行官方 Bazel 可执行文件 |
| `full` | `rattle-harness-bazel-repos-9.3.1-linux-x86_64.tar.gz` | 核对依赖清单，在禁止 Bazel 下载的情况下构建 |

在 Linux 上任选下列一条命令。脚本会在创建工作目录前列出所有缺失或不可读的文件。

```sh
bash check-bundle smoke
bash check-bundle proof
bash check-bundle full
bash check-bundle upstream
```

四种模式均使用 Bash、GNU coreutils、tar 和 gzip。脚本遇到失败就停止，
会打印工作目录并保留其中的 `prefix/` 和 `reports/`。可将尚不存在的目录名
作为第二个参数指定工作目录。该位置须可写且允许运行程序。

**完整构建**需要 Python 3.11+ 读取依赖清单，以及 Git、GCC、`cmp` 和 GNU 构建工具。
`full` 使用附带的编译器运行 `scripts/test`，逐字节比对重建的引擎和包内的引擎，
再运行 `scripts/recheck.py`。[Bazel 9.3.1](https://github.com/bazelbuild/bazel/releases/tag/9.3.1)
压缩包内含原始 Linux 可执行文件、组件许可和官方摘要地址。
[仓库缓存包](bazel-cache.md)只提供构建输入。执行预构建测试无需这两个包。

**上游对照**模式 `upstream` 先执行 `full`，再在 Rattle 自己的工作区运行已安装的 CLI。
它使用新的输出目录，禁用 Bazel 下载，检查不受支持的混合证明配置是否被拒绝，
并比对[选定的 388 个目标](results.md)的产物，包括 8 个运行时目标、289 个库定理
和 91 个 AnTT 测试。请为编译器证明预留额外磁盘空间。两组大型验证允许每次
Bazel 调用运行两小时，日常 CLI 的默认超时不变。

两种构建模式都需要不含空白字符的路径。如果 `/tmp` 挂载了 `noexec`，请将
`TMPDIR` 指向允许运行程序的目录。Bazel 默认并行执行八项动作，
可用 `RATTLE_BUILD_JOBS=2 bash check-bundle full` 降低并发。
单个编译器证明仍可能需要数 GiB 内存。

## 安装二进制发布包

从下载目录开始，解压后即可试跑。最后三条命令将程序安装到用户目录并检查版本。

```sh
sha256sum -c rattle-test-0.2.0-linux-x86_64.tar.gz.sha256
tar -xzf rattle-test-0.2.0-linux-x86_64.tar.gz
cd rattle-test-0.2.0-linux-x86_64
bin/rattle-test --version
demo/run --show-output
scripts/install "$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
rattle-test --version
```

安装器在指定前缀中写入 `bin/rattle-test`、`libexec/rattle-test/` 和
`share/doc/rattle-test/`。请保留符号链接和程序的相对位置。卸载时先确认前缀，
再移除这三处。示例留在解压目录。各项目可在 `.rattle-test/` 中保存失败索引。

安装器会锁定前缀，在临时目录让引擎列出一条测试，再通过监护程序运行启动器。
检查通过后才替换文件。无关路径、旧安装目录内的额外文件及安装子目录中的
符号链接会阻止替换。如需并存，请换一个前缀。替换失败时安装器会尝试回滚，
但断电或 SIGKILL 可能中断操作。升级期间请避免同时启动新任务。

## 可选的独立证明工具包

将 `rattle-test` 放入 `PATH` 后，回到下载目录解压[证明工具包](proof-tools.md)。
无需联网或安装 Bazel，即可用两个 AnTT 内核检查 Gate 和固定的 13 条 Schedule 陈述。

```sh
sha256sum -c rattle-proof-tools-3237c149-linux-x86_64.tar.gz.sha256
tar -xzf rattle-proof-tools-3237c149-linux-x86_64.tar.gz
cd rattle-proof-tools-3237c149-linux-x86_64
export ANTT="$PWD/bin/antt" ANTT_CORE="$PWD/bin/antt-core"
rattle-test verify --antt gate --show Gate.has-proof
rattle-test verify --antt schedule --expect schedule/statements.json --json checked.json
```

## 准备上游源码和编译器

如果已有 Harness 仓库，请在仓库根目录开始。要使用本地归档，请先将
`downloads` 设为它们所在目录的绝对路径，例如 `downloads="$HOME/Downloads"`。

如果使用源码包，请在下载目录中确认还没有 `rattle-harness/`，记下当前目录后再
进入解压的源码目录。请保留包内符号链接，并在同一终端会话中完成后续步骤。

```sh
downloads="$PWD"
sha256sum -c rattle-harness-0.2.0-src.tar.gz.sha256
tar -xzf rattle-harness-0.2.0-src.tar.gz
cd rattle-harness
```

请保留完整的 Rattle 仓库，与 Harness 并排放置，以便内层 Bazel 模块找到
同级的 AnTT 和 x86 模型。

```text
projects/
  rattle-harness/
  rattle/
    antt/
    x86-model/
    rattle/
      build/rattle
```

本项目固定使用的上游提交为 `3237c1496bb7566637d2bacf51c67d8c984d4e56`。

将 [Bazelisk](https://bazel.build/install/bazelisk) 安装为 `bazel`，或直接使用 Bazel 9.3.1。
首次验证程序逻辑和标准库需要额外时间。

如果有上游 Git bundle，可以在 Harness 根目录运行以下命令创建 `../rattle`。
校验文件使用相对路径，因此在子 shell 中切回下载目录核验。请确认输出的提交号与
上方一致。Cargo 和 Bazel 的依赖仍需网络或可信缓存。

```sh
(cd "$downloads" && sha256sum -c rattle-upstream-3237c149.bundle.sha256) &&
    git clone -- "$downloads/rattle-upstream-3237c149.bundle" ../rattle
git -C ../rattle rev-parse HEAD
```

### 从源码自举编译器

根据[上游构建说明][bootstrap]，建议至少准备 32 GiB 内存，安装 Bash 4.4+、
GNU coreutils 8.31+ 和 Rustup。

```sh
scripts/bootstrap
scripts/build
scripts/demo
```

脚本会在上游仓库不存在时克隆固定版本，遇到不同提交会报错。已有编译器会被保留。首次自举会由上游脚本重建各阶段的目录，通常需要数小时，长时间没有新日志也可能是正常情况。

### 使用预构建编译器

如果 `../rattle` 已是指定版本，跳过下面的克隆步骤。
否则，从 GitHub 获取指定版本。

```sh
git clone https://github.com/anthropics/rattle.git ../rattle
git -C ../rattle checkout --detach 3237c1496bb7566637d2bacf51c67d8c984d4e56
```

请先确认信任该编译器，且 `../rattle/rattle/build/rattle` 尚不存在。
然后在 Harness 根目录执行

```sh
(cd "$downloads" && sha256sum -c rattle-3237c149-linux-x86_64.tar.gz.sha256) &&
    tar -xzf "$downloads/rattle-3237c149-linux-x86_64.tar.gz" -C ../rattle/rattle
scripts/build
scripts/demo
```

压缩包只包含上游编译器和相关版权声明。构建仍要检查程序逻辑、标准库和 Harness 的证明。需要独立复核时，`scripts/check-schedule --both` 可以按需构建 AnTT 命令行工具。

### 自定义目录

假设上游源码位于 `/opt/rattle`，请执行 `export RATTLE_SOURCE=/opt/rattle`。
构建脚本和 CLI 会从这个外层目录找到内层模块。直接调用 Bazel 时，
可把以下配置加入不纳入版本管理的 `user.bazelrc`。

```text
common --override_module=rattle=/opt/rattle/rattle
```

用 `export BAZEL=/absolute/path/to/bazelisk` 指定启动器。离线归档可通过 `common --distdir=/path/to/archives` 提供。构建配置和缓存都应来自可信来源。

## 准备禁止 Bazel 下载的构建

已有[可选仓库缓存包](bazel-cache.md)时，按说明解压、检查后，把解压目录当作下方的
`repos` 使用，跳过下载步骤。如需自行准备缓存，请继续阅读。

在可联网的构建机上准备好相邻上游仓库和编译器，用全新的仓库缓存获取当前模块的依赖。

```sh
cache="$(mktemp -d)"
bazel --batch --output_user_root="$cache/fetch" fetch --lockfile_mode=error \
    --repository_cache="$cache/repos" --repo_contents_cache="$cache/contents" //...
printf '%s\n' "$cache/repos"
```

将完整的 `repos` 目录复制到离线机，包括 `content_addressable`，并核对内容和摘要。日常构建在 `user.bazelrc` 中加入以下配置，替换为实际绝对路径。

```text
common --repository_cache=/opt/cache/repos
common --repository_disable_download
```

这一步覆盖同平台下当前模块所需的外部仓库。离线机仍需安装 Bazel 9.3.1 和匹配的系统工具，备好完整上游源码与编译器。上游自举另需 Cargo 依赖。禁止 Bazel 的仓库下载不能替代网络隔离。若想在同一工具链上重新构建并比对解压后的发布包，请把仓库缓存目录直接传给 `scripts/check-release`。该检查忽略本地 Bazel 配置文件，包括 `user.bazelrc`。

## 检查安装

在 Harness 根目录验证账本库、列出用例，再分别通过 CLI 和 Bazel 运行测试目标。

```sh
export PATH="$PWD/build:$PATH"
rattle-test verify //examples/ledger:ledger
rattle-test list //examples/ledger:ledger_test
rattle-test //examples/ledger:ledger_test --show-output
bazel test --nocache_test_results //examples/ledger:ledger_test
```

在源码仓库中执行 `scripts/install "$HOME/.local"` 会先构建再安装。随附的文档和示例源码
只包括安装器清单中明确列出的文件。

## 重新生成发布文件

在已跟踪文件没有改动的 Git 仓库中运行 `scripts/dist-source`，会将当前提交的文件导出到
`rattle-harness/` 前缀下，保留可执行权限和符号链接。源码包、校验文件和配套的
`check-bundle` 脚本都写入 `dist/`。这一步无需编译器。若只需导出上游 Git bundle，
可运行 `scripts/dist-upstream source`。脚本先从归档克隆到临时目录并执行
`git fsck --full`，通过后才替换原有归档。

要生成全部发布文件，请在 Linux 构建机上使用干净的 Harness 仓库。先自举固定版本的
上游编译器，保留 Cargo 构建产物和版权声明，再按上文准备专用的 `$cache/repos`。
把下面的 Bazel 路径替换为官方 Bazel 9.3.1 Linux 可执行文件的实际位置。

```sh
scripts/dist-source
scripts/dist
scripts/dist-upstream all
scripts/dist-bazel /path/to/bazel-9.3.1-linux-x86_64
python3 -B scripts/dist_cache.py --pack "$cache/repos"
python3 -B scripts/dist_kit.py dist
(cd dist && bash check-bundle full)
```

`scripts/dist` 会先运行包内示例，再生成二进制归档。`scripts/dist-upstream all`
生成上游 Git bundle、编译器包和证明工具包。请保留各归档配套的校验文件。
`dist_kit.py` 将七个归档、校验文件和脚本打成离线包。它会核对源码、安装文档、
启动链接和可执行权限。另用 `scripts/check-release` 可以重新构建并比对原生程序。
最后一条命令在新工作目录中复验分装归档。

## 常见问题

| 现象 | 排查方法 |
| --- | --- |
| 找不到 `build/rattle` | 检查内层路径和上游版本。`scripts/build` 不会自动启动耗时的自举 |
| CPU 不兼容 | 用 `lscpu` 确认 AVX2 等 x86-64-v3 指令可用。使用 v4 优化的程序还有额外要求 |
| 构建超时 | 每次 Bazel 调用默认上限为 1,800 秒。冷构建可加 `--build-timeout 7200` |
| 子进程监护失败 | 检查 `/proc`、进程数、文件描述符上限和容器策略。监护失败退出 3 |
| 程序启动即终止 | Rattle 默认保留 256 MiB 虚拟表空间。先尝试继承操作系统的内存限制 |
| 切换版本后仍使用旧编译器 | 检查 `RATTLE_SOURCE`、`user.bazelrc` 和 Bazel 实际加载的模块，再重新构建 |

[upstream]: https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56
[bootstrap]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source
