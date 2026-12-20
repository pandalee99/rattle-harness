# Rattle 原生测试协议

[English](protocol.md) · [命令参考](cli.zh-CN.md) · [验证边界](verification.zh-CN.md)

## 一组测试对应三个文件

上游 [`rattle_test` 规则][rules]将测试程序与编译器生成的清单绑定。
编译器负责宏展开、条件编译、模块路径和仅测试可见的依赖。Harness 从
这些产物读取预期行为，不需要给源文件再加一套标记。

| 产物 | 来源 | 用途 |
| --- | --- | --- |
| 测试清单 | `NAME.tests` 的 `CrateInfo.test_list` | 每个测试的 ID、全名、忽略及 panic 条件 |
| 普通程序 | `TARGET_harness` | 执行没有 I/O 契约的测试 |
| I/O 程序 | `TARGET_io_harness` | 执行有 I/O 子句的测试，检查初始日志条件 |

`NAME` 是 crate 名，`TARGET` 是上游测试目标名。上游会把目标名中的点
替换为下划线。没有 I/O 测试时，I/O 程序可能是零字节占位文件。

使用 `--suite` 时，请从同一次构建取得三个文件。单独一份清单没有证明
结论。当前协议没有版本握手，如果两份不同来源的程序都接受同一个 ID，
单靠协议无法检测文件混用。

## 清单和选择

以下 ID 只演示格式，实际值由[编译器][listing]生成。

```text
0aa123456789abcd maths::addition
0aa123456789abce maths::slow::stress ignored
0aa123456789abcf maths::bounds::empty panics
0aa123456789abd0 maths::bounds::label panics 69730a2a
```

- 编译器把 64 位 ItemId 写成 16 个小写十六进制数字。读入时兼容 1 到 16 位
  大小写数字，不接受符号、`0x` 前缀或分隔符。
- 字段用空格或制表符分隔，允许两端的水平空白。每条记录必须以 LF 或
  CRLF 结尾，文件末尾也接受单个 CR。缺少行尾会被拒绝，避免传输中断
  时把一段仍然合法的十六进制前缀误当成完整的预期消息。
- 测试名包含 crate 以及模块路径。支持编译器产生的 `r#type`、`item-2` 和
  `block-1` 等路径片段。`#[cfg(test)]` 中的宏还可以在实现块或匿名常量下生成测试，
  例如 `paths::impl-Render-for-Point::draw::block-1::inner`。
  用 `rattle-test list //tests/paths:paths_test` 可查看七种实际路径。
  `--module paths::unnamed-constant` 不会选中 `unnamed-constant-2`。
  空记录、未知条件、非法字符和错误的十六进制串会导致整份输入被拒绝。
- `panics` 后可跟偶数位的十六进制串。最后一条要求匹配 `is`、换行符和
  字面星号这四个字节。未给消息时只要求发生 panic。损坏的消息条件不会
  自动降为无条件匹配。
- 上游把忽略状态作为单个结果写入清单，同时丢弃忽略理由及可能并存的
  `should_panic`。显式运行忽略项时只能按普通返回处理。需要恢复完整
  预期时请去掉 `#[ignore]` 后重新构建。

模块筛选从 crate 起按路径段匹配。对于 `maths::bounds::empty`，`maths` 和
`maths::bounds` 都是其模块，`bounds` 和 `maths::bound` 都不匹配。
glob 对整个名称区分大小写，`*` 可以跨越 `::`，`?` 匹配一个字节。
方括号、点和反斜线均按字面量匹配。实现先处理固定的头尾，再从左向右
寻找中间段。文字搜索使用短串比较或 KMP，混合 `?` 的段使用 Shift-And，
避免递归展开星号。

## 运行与判定

先启动普通程序，把 ID 作为唯一的命令行参数。输入流为 EOF，输出和错误流
分开捕获。返回值通过[编译器入口转换][entry]和[上游程序][protocol]映射到
测试协议。例如，`Err` 和非零 `u8` 都会得到 51。

| 实际观察 | 解释 |
| --- | --- |
| 正常退出 50 | 正常返回。若要求 panic 则失败 |
| 正常退出 51 | 测试返回失败值 |
| 普通程序退出 52 | 保留本次尝试，使用同一 ID 启动 I/O 程序 |
| I/O 程序退出 52 | 两边都无法识别该 ID，属于基础设施错误 |
| 其他退出值，包括 0 | 没有遵守成功返回协议 |
| SIGILL | Rattle 的 panic 约定。存在消息约束时还需匹配消息 |
| SIGTRAP | 可能是栈或运行时资源耗尽 |
| 其他信号 | 异常终止 |

正常退出 132、133 或 124 与信号和超时分开记录。超时由监控器的单调时钟
判定。上游无法区分任意非法指令和无消息 panic，主动退出 50 也可能伪装
成功。因此即使有处理器特性检查，也应只信任来源明确的测试。

## panic 与断言

从标准错误末尾最多去掉一个 LF。在各行开头查找最后一个合法标记，即
`panicked: ` 或 `panicked at LOCATION:` 后接 LF。如果没有行首标记，则
接纳第一个嵌在行内的标记，兼容前一条输出未换行的情况。

只在标记后的负载中查找完整预期字节，因此文件名不参与匹配。NUL、
换行、无效 UTF-8 和正则元字符都没有特殊意义。捕获被截断时无法可靠核对
消息，报告为基础设施错误，也不会通过重试掩盖证据缺失。

标准断言前缀可以帮助诊断 `assert!`、`assert_eq!` 和 `assert_ne!`。自定义
消息、钩子或无输出的受限代码可能只留下 panic 信号。任意 panic 也可能打印
类似断言的文字。分类是诊断线索，不具备独立的证明效力。

[清单库](../catalog/src/lib.rt) 里的 `hex_pair` 有全函数契约。
[用例](../catalog/src/tests.rt) 遍历所有字节对，同时覆盖格式、重叠子串、
二进制诊断和通配符边界。修改协议后运行 `bazel test //catalog:catalog_test`
并用相同产物执行 `scripts/benchmark.py --compare`。

[rules]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/rules.bzl
[listing]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/cli/rattle/src/testing.rt
[entry]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/typeck/src/checker/closures/entry.rt
[protocol]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/bazel/harness/protocol.rt
