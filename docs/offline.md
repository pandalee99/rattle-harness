# Rattle Harness 0.2.0 offline kit · 离线包

## Check the archives · 核对归档

Authenticate the outer tar's checksum through a trusted channel before
unpacking it. Review `check-bundle` and run the following from the
directory containing this README. With Bash and Python 3.9+ available as
`python3`, you can check the seven archives on a non-Linux host too.

解包前请通过可信渠道核对外层 tar 的摘要。审阅 `check-bundle` 后，
在本文件所在目录执行以下命令。只要有 Bash 和可用 `python3` 调用的
Python 3.9+，在 Linux 以外的系统也能核对七个归档。

```sh
bash check-bundle --verify-only full
```

`--verify-only` compares each archive with its `.sha256` file. It neither
extracts nor executes the contents. The checksums alone cannot authenticate
the files. On Linux, `sha256sum -c SHA256SUMS` also checks the script,
this guide and the individual checksum files.

`--verify-only` 按各归档的 `.sha256` 文件核对摘要，不解压或执行包内程序。
摘要本身无法认证来源。在 Linux 上，下面的 `sha256sum` 命令还会核对脚本、
本指南和各个校验文件。

## Run the demo on Linux · 在 Linux 上试跑

Use **x86-64-v3 Linux**, glibc 2.34+, Python 3.10+, Bash, GNU coreutils,
tar, gzip, readable `/proc` and executable temporary storage. The same
requirements apply to a remote host or VM. Run only trusted programs.
Choose a new destination for each check.

需要 **x86-64-v3 Linux**、glibc 2.34+、Python 3.10+、Bash、GNU coreutils、
tar、gzip、可读的 `/proc` 及允许运行程序的临时目录。远端主机或虚拟机也须
满足这些条件。只运行可信程序。每次检查请使用尚不存在的目录。

```sh
sha256sum -c SHA256SUMS
bash check-bundle smoke demo-check
demo-check/prefix/bin/rattle-test --version
demo-check/rattle-test-0.2.0-linux-x86_64/demo/run --show-output
```

The two shards should yield six passes and one ignored case in
`demo-check/reports/smoke/combined.json`. The script then runs the ignored
case separately. `smoke` uses prebuilt programs and checks no proofs.
To install the CLI for your account, run

两片合并后的 `demo-check/reports/smoke/combined.json` 应记录 6 条通过、
1 条忽略。脚本随后单独执行被忽略的用例。`smoke` 使用预构建程序，不复核证明。
如需安装到自己的用户目录，运行

```sh
demo-check/rattle-test-0.2.0-linux-x86_64/scripts/install "$HOME/.local"
```

## Check proofs or rebuild · 复核证明或重新构建

Choose one command. Each mode includes the earlier checks.
任选一条命令，每一级均包含前面的检查。

```sh
bash check-bundle proof proof-check
bash check-bundle full full-check
bash check-bundle upstream upstream-check
```

| Mode · 模式 | Additional checks · 新增检查 | Suggested free disk and RAM · 建议预留磁盘和内存 |
| --- | --- | --- |
| `proof` | Recheck Gate and Schedule with both AnTT kernels · 用两个 AnTT 内核复核 Gate 和 Schedule | — |
| `full` | Build Harness, run the tests, compare the engine bytes and recheck its proofs · 从源码构建 Harness、运行测试、逐字节比对引擎并复核证明 | 20 GiB disk, 16 GiB RAM |
| `upstream` | Compare 388 selected Bazel targets in Rattle and require exit 6 for unsupported mixed configurations · 对照上游选定的 388 个 Bazel 目标，确认不受支持的混合配置返回 6 | 120 GiB disk, 64 GiB RAM |

Both build modes require Python 3.11+, Git, GCC, GNU build utilities,
`cmp` and a path without whitespace. They use the supplied Rattle
compiler and repository cache with Bazel downloads disabled. Neither
bootstraps the compiler. Resource use varies. In `upstream`, the library
theorem files alone exceed 12 GB. To reduce the default eight Bazel jobs,
use `RATTLE_BUILD_JOBS=2 bash check-bundle full full-check`. This leaves
the memory use of each action unconstrained.

两种构建模式均需 Python 3.11+、Git、GCC、GNU 构建工具、`cmp` 及不含空白字符的路径。
它们使用随附的 Rattle 编译器和仓库缓存，禁用 Bazel 下载，不重新自举编译器。
实际资源用量随环境变化。`upstream` 的库定理文件就超过 12 GB。
Bazel 默认并行执行八项动作，可用 `RATTLE_BUILD_JOBS=2 bash check-bundle full full-check`
降低并发。这不会限制单个动作的内存用量。

### Use the built workspace · 使用构建后的工作目录

After `full`, find the guide at `full-check/rattle-harness/README.md`
and reports under `full-check/reports/`. For `upstream`, replace
`full-check` with `upstream-check`. The comparison and logs are in
`upstream-check/reports/upstream/`.

完成 `full` 后，中文指南位于 `full-check/rattle-harness/README.zh-CN.md`，
报告保存在 `full-check/reports/`。完成 `upstream` 后请将 `full-check` 换成
`upstream-check`，对照清单和日志位于 `upstream-check/reports/upstream/`。

```sh
cd full-check
export PATH="$PWD/tools:$PWD/prefix/bin:$PATH"
bazel --version
cd rattle-harness
rattle-test list //examples/ledger:ledger_test
rattle-test //examples/ledger:ledger_test --ignored
rattle-test verify //policy:policy
```

## Read a saved report locally · 在本机查看报告

From the Harness **source directory**, use Python 3.9+ on macOS or Linux
to open the sample below. Substitute the path to your saved JSON file to
see its results. On Windows use `py -3 host/rattle-test show examples/reports/ledger.json`.
`show` reads the record without running commands or checking proofs.

在 Harness **源码根目录**中，macOS 或 Linux 用户可用 Python 3.9+ 运行以下命令，
将示例路径换成自己的 JSON 报告即可。Windows 用户运行
`py -3 host/rattle-test show examples/reports/ledger.json`。
`show` 只读记录，不执行命令或复核证明。

```sh
python3 host/rattle-test show examples/reports/ledger.json
```
