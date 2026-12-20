# Rattle proof tools · 独立证明工具

This optional Linux archive contains upstream `antt` and `antt-core`,
their library sources, notices and two runnable projects. Use the companion
`rattle-test` release, or set `RATTLE_TEST` to `host/rattle-test` in the
source checkout. The commands below need Python 3.10+ and x86-64-v3 Linux.
They need neither Bazel nor the Rattle compiler.

本包包含上游 AnTT 工具、库源码、许可证和两个可运行项目。请安装配套的
`rattle-test`，或将 `RATTLE_TEST` 设为源码中的 `host/rattle-test` 绝对路径。
以下命令需要 Python 3.10 以上和 x86-64-v3 Linux。无需 Bazel 或 Rattle 编译器。

```sh
export ANTT="$PWD/bin/antt"
export ANTT_CORE="$PWD/bin/antt-core"
"${RATTLE_TEST:-rattle-test}" verify --antt gate --show Gate.has-proof --json gate.json
"${RATTLE_TEST:-rattle-test}" verify --antt schedule --expect schedule/statements.json \
    --json checked.json --junit checked.xml
```

The gate example needs no native extensions. Schedule uses `nat`. The
reviewed baseline includes all 13 scheduling statements and a digest of
all content hash lines printed for them. Review the baseline independently
before using it for release decisions. These commands check mathematical
claims. A Rattle build is still necessary to check executable contracts.

Gate 不需要原生扩展。Schedule 使用 `nat`。基线覆盖 13 条调度定理及内核为它们
输出的所有内容哈希行。用于发布前，请独立审阅基线。这里复核的是数学结论，
可执行代码的契约仍需通过 Rattle 构建检查。

The tools come from [the pinned Rattle checkout](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56)
using the bootstrap's pinned Rust musl toolchain and allocator. See
`notices/` for attribution. Reproduce with `scripts/dist-upstream tools`
after bootstrapping the same checkout.
