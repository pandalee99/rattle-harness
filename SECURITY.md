# Reporting a security issue

Use [private reporting](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately)
under **Security → Report a vulnerability** on the repository hosting the
affected version if private reporting is enabled. Otherwise, ask a
maintainer for a private contact in a public issue. Leave out the
reproducer, private logs and sensitive details until you have that contact.

In the private report, include the revision, operating system, command,
expected behavior and what actually happened. Mention whether the problem
affects test isolation, report integrity or the scope of a proof. A small
example with invented inputs helps us reproduce it.

## Running tests from other people

A build can execute repository rules, toolchains and arbitrary project
code. Run contributions from outside your trust boundary on disposable
workers without secrets, trusted cache write access or host directory
mounts. The [Linux monitor](guard/README.md) handles timeouts and process
cleanup. It does not confine filesystem or network access.

Test output, paths and reproduction commands can contain private data.
Review them before posting a report. Treat a downloaded report as data.
`show` does not execute embedded commands. Review any command before
copying it to a shell.

## Trusting a result

* A release checksum detects corruption when you have a trusted digest.
  A colocated checksum cannot authenticate a publisher.
* `--suite` runs supplied artifacts without establishing their origin or
  proof status. `merge` verifies consistency across worker reports. It
  cannot authenticate a worker or recover proof evidence the worker omitted.
* Review the [proof boundary](docs/verification.md) and
  [protocol assumptions](docs/protocol.md) before gating a release.

## 私下报告安全问题

若托管平台启用了私密报告，请使用仓库的安全报告入口。否则可开一个只询问
私下联系方式的 issue，等取得联系后再提交复现方式。公开内容中请勿放入
敏感细节、原始日志或凭据。外部贡献应在无密钥、与可信缓存隔离的临时环境中
构建和运行。详见[验证边界](docs/verification.zh-CN.md)。
