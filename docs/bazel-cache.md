# Bazel repository cache · Bazel 仓库缓存

This optional archive contains the public raw downloads for building Rattle
Harness with Bazel 9.3.1 on x86-64 Linux. Extract in an empty directory.
Verify the outer checksum against a trusted source first. Keep the extracted
cache writable by the build user. Use matching system tools, Bazel itself,
the pinned upstream checkout and its compiler. The archive omits build
results, processed repositories, Cargo's bootstrap cache and user settings.

这是可选的原始依赖包，适用于 x86-64 Linux 和 Bazel 9.3.1。请先从可信渠道核对
压缩包的摘要，解压到空目录，并让构建用户可写。构建机仍需准备 Bazel、系统工具、
指定的上游仓库和编译器。包中不含构建结果、解压后的外部仓库、Cargo 自举缓存
或用户配置。

## Use · 使用

In a source checkout, set `cache` to the extracted directory and add
these settings in `user.bazelrc`. Substitute its absolute path.

在 Harness 源码目录中，将以下配置写入 `user.bazelrc`，并替换为实际绝对路径。

```text
common --repository_cache=/opt/rattle-harness-bazel-repos-9.3.1-linux-x86_64
common --repository_disable_download
common --lockfile_mode=error
```

To audit a fresh cache with Python 3.11+, run the following commands before
the first build. The inventory records each file's length, SHA-256, canonical
ID markers and public source URL. A mirror can supply identical bytes.

首次构建前可用 Python 3.11+ 独立检查清单、字节数、摘要、空的规范 ID 标记及
各文件的公开来源。镜像可提供同样的内容。随后执行构建。

```sh
cache=/opt/rattle-harness-bazel-repos-9.3.1-linux-x86_64
python3 -B scripts/dist_cache.py "$cache" > checked-inventory.json
cmp checked-inventory.json "$cache/inventory.json"
scripts/build
```

## Contents · 来源与许可

The registry metadata and patches come from the
[Bazel Central Registry](https://github.com/bazelbuild/bazel-central-registry)
under Apache-2.0. The archive includes the license text. The third-party
source and toolchain archives retain their original notices and licenses
inside each unmodified download. Look up the digest in `inventory.json`.
Find the original bytes at `content_addressable/sha256/DIGEST/file`.
For a newly populated, dedicated repository cache, maintainers can run
`python3 -B scripts/dist_cache.py --pack "$cache"` to write an archive to
`dist/`. Unrecognized downloads are rejected. Test it by rebuilding from an
empty output base with `scripts/check-release`. Download controls alone do
not guarantee network isolation.

注册表元数据和补丁来自上方链接的 Bazel Central Registry，采用 Apache-2.0 许可。
包内包含许可文本。工具链和第三方源码均保持原压缩包内的许可和声明。
在 `inventory.json` 中查找摘要后可定位相应的原始文件。
维护者可通过 `--pack` 从专用缓存打包。脚本拒绝来源不明的下载文件。务必再用
`scripts/check-release` 检查全新构建。禁止 Bazel 下载不能保证网络隔离。
