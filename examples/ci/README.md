# CI integration

The repository's `Host checks` workflow runs the portable reader, Unix
CLI and packaging tests, and the Linux process monitor on hosted runners.
It has no Rattle toolchain and cannot establish a proof or runtime verdict
for your project. Use the separate [native workflow](github-actions.yml)
below on trusted infrastructure.

Run [test.sh](test.sh) in a Rattle Bazel module. Set `RATTLE_TEST` to the
executable, or install it on `PATH`. The script propagates the CLI exit status.
Retrying once can expose intermittency. A flaky pass still fails the job.
Shard zero first runs `verify` on the same labels. With `//...` this also
checks independent `antt_library` targets. Its reports are `verify.json`
and `verify.xml`. It also saves an unsharded `plan.json`. Each shard validates
its own test programs before execution.

```sh
export RATTLE_TEST=./build/rattle-test SHARD_COUNT=2
export ARTIFACTS_DIR="$(mktemp -d)"
for shard in 0 1; do
    SHARD_INDEX=$shard examples/ci/test.sh //examples/ledger:ledger_test
done
"$RATTLE_TEST" merge --plan "$ARTIFACTS_DIR/plan.json" \
    "$ARTIFACTS_DIR"/tests-*.json --json "$ARTIFACTS_DIR/combined.json" \
    --junit "$ARTIFACTS_DIR/combined.xml" --state "$ARTIFACTS_DIR/failed-index.json"
```

To use [github-actions.yml](github-actions.yml), copy it to
`.github/workflows/rattle.yml` in this repository. For another project,
install the CLI on the runner, remove both build steps and the `RATTLE_TEST`
entry, then call `rattle-test merge` from `PATH`. Copy the shell script too.
Adapt the label pattern if needed.

* Use trusted, isolated x86-64-v3 Linux runners with Python 3.10+, Bazel 9.3.1,
  a C toolchain and the [pinned Rattle checkout](../../docs/installation.md)
  at `/opt/rattle`. A warm Bazel disk cache reduces repeated proof work.
  The sample targets pushes to main and manual dispatch. Do not expose a
  persistent runner or trusted cache to unknown pull requests.
* The two matrix entries must use the same commit and shard count. A failed
  entry does not cancel its sibling. [Checkout](https://github.com/actions/checkout)
  does not persist credentials here. [Upload artifact](https://github.com/actions/upload-artifact)
  publishes the reports even after a failed test. Restrict access because
  process logs may contain project data.
* The final job uses [Download artifact](https://github.com/actions/download-artifact)
  and replays all recorded attempts against the unsharded plan. Require
  **both matrix jobs and the merge job** to succeed. A missing shard,
  mixed configuration, mismatched binaries or contradictory verdict fails
  the merge. The check cannot authenticate the workers. Preserve the
  originals alongside the combined files.
* To let Bazel schedule shards itself, use the [native rule](../../docs/bazel.md)
  with `shard_count` and run
  `bazel test --override_module=rattle=/opt/rattle/rattle --define=checked=off --run_validations //...`.
  Bazel owns the outer timeouts, exit code and test cache in this mode.
  Do not also partition those tests in a CI matrix.
* For a filter that must find a test somewhere, run the standalone CLI.
  Under Bazel's global `--test_filter`, unrelated test targets may match
  nothing. A missing standalone selection fails with status 5.

## Investigate a failed shard

After checking the reports, `merge` prints up to ten warnings and the
first ten failing cases in plan order. Use the shard number to find each
case's original logs. The combined JSON keeps the full list. To rerun the
failures on the same checkout, download the compact index and use the seed
and retry policy from [test.sh](test.sh).

```sh
rattle-test rerun --from combined/failed-index.json --no-state \
    --seed 735 --retries 1 --fail-flaky
```

The index selects cases. The flags supply the execution settings.
If you changed the seed, limits or retries, use the hint printed by
`merge` with the path to your downloaded index. Without an index, the
saved combined report also works as the input to `--from`.

## 中文接入说明

仓库自带的 `Host checks` 工作流在托管环境检查报告阅读器、Unix 命令行与打包流程、
Linux 监控器。该工作流没有 Rattle 工具链，不能为项目的证明或测试结果背书。
完整原生检查使用本目录的 [独立示例](github-actions.yml)，需要可信的构建环境。

在项目根目录执行上面的脚本片段，可在本地模拟两个工作节点。分片 0 先运行
`verify`，然后生成未分片清单 `plan.json`。每个分片执行自己的用例，失败后
重试一次。重试成功仍以 flaky 阻止发布。最终 `merge` 会依照计划复核所有
进程判定及用例覆盖范围，生成联合 JSON 和 JUnit。每轮使用新的产物目录。

把 [GitHub Actions 示例](github-actions.yml)复制到 `.github/workflows/rattle.yml`。
工作节点需要可信、隔离的 x86-64-v3 Linux，具备 Python 3.10+、Bazel 9.3.1、
C 工具链和 `/opt/rattle` 下的固定上游源码及编译器。模板只响应 main 推送和
手动触发。其他项目可以先安装 CLI，复制 [test.sh](test.sh)，去掉两个构建步骤
及 `RATTLE_TEST` 变量，改用 `PATH` 上的 `rattle-test merge`。按项目调整目标。

两个分片都要完成，分片作业与合并作业都成功才能通过门禁。分片缺失、配置或
程序不同、进程事实与判定矛盾均会导致合并失败。复核无法认证记录来源，请限制
报告访问权限并保留原始文件。核对成功后，`merge` 最多展示十条警告和按计划
顺序排列的前十个失败用例。可按分片编号查阅原始日志，或打开合并后的 JSON
查看完整列表。

重跑失败时只需下载精简索引，在同一版本的项目中执行上面的 `rerun` 命令。
索引负责选择用例，`--seed 735 --retries 1 --fail-flaky` 沿用示例脚本的
种子和重试策略。若修改了种子、资源限制或重试策略，请按 `merge` 输出的
提示重跑，并把索引路径换成本地文件路径。没有索引时，也可将合并报告
交给 `--from`。

如果启用 [Bazel 原生分片](../../docs/bazel.zh-CN.md)，请让 Bazel 负责切分，
避免在矩阵中重复切分同一批用例。
