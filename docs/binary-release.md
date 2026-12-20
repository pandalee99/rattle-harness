# Rattle Harness · Linux x86-64-v3

This directory runs in place. It needs Python 3.10+, glibc 2.34+, AVX2,
`/proc` and writable temporary storage. The demo executes the bundled
ledger programs in isolated processes. Its warning reminds you that
replaying a binary cannot establish its proof.

本目录可以直接运行。需要 Python 3.10 以上、glibc 2.34 以上、AVX2、
`/proc` 和可写的临时目录。示例运行随包提供的账本测试程序。回放已有
二进制不能证明其构建来源，因此工具会提示这一点。

```sh
bin/rattle-test --version
demo/run
demo/run -k receipts --show-output
demo/run --json ledger.json --junit ledger.xml
bin/rattle-test show ledger.json --all
```

For an optional user-local installation, run the following commands.
如需安装到用户目录，请执行以下命令。

```sh
scripts/install "$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
rattle-test --help
```

Read `share/doc/rattle-test/README.md` for source builds, CLI reference,
Bazel, CI, proof checks and limitations. Licenses are under
`share/doc/rattle-test/licenses/`. The separate compiler and proof tools
archives are optional.

中文文档入口为 `share/doc/rattle-test/README.zh-CN.md`。其中包含源码构建、
命令参考、Bazel、持续集成、证明检查与限制。第三方许可证位于
`share/doc/rattle-test/licenses/`。编译器包和证明工具包均可按需选用。
