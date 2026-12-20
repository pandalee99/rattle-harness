<img align="right" src="../assets/mark.svg" width="56" height="56" alt="">

# Rattle Harness

[English](../../README.md) | [简体中文](../../README.zh-CN.md) | **日本語** | [한국어](README.ko.md) | [Español](README.es.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | [Português (Brasil)](README.pt-BR.md)

`rattle-test` は Rattle のコンパイラが生成したテスト一覧を読み込みます。
既存の `#[test]` や Bazel の `rattle_test` をそのまま使い、
テストを 1 件だけ実行したり、ライブラリの証明だけを検査したりできます。

## 保存したレポートを読む

リポジトリのルートで Python 3.9 以降を使います。Windows では
`python3` を `py -3` に置き換えてください。コンパイラは不要です。

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

最初の例は 6 件が成功し、1 件が無視された記録です。次の例では
[7 行目のアサーション](../../examples/failures/src/lib.rt#L7)が
`Some(8)` を期待していますが、実際の値は `Some(9)` です。
`show` はテストを実行せず、元の終了コードを返します。
2 番目のコマンドは `-k` で表示を絞っても終了コードが 1 になります。

## Linux で台帳のテストを実行する

実行と証明の検査には x86-64-v3 対応の Linux、Python 3.10 以降、
Bazel 9.3.1 が必要です。[インストール手順](../installation.md)に従って
`../rattle` に指定の Rattle とコンパイラを用意し、このリポジトリに戻ります。

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

[台帳の例](../../examples/ledger/src/lib.rt)で、まずレシートに
`paid 9` と出力されることを確認します。次に、通常は除外される
金額の組み合わせのテストだけを実行します。

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

テストが失敗したら、修正後に `rattle-test rerun` で失敗したものだけを
再実行できます。CI で再試行後の成功も失敗として扱うには
`--retries 1 --fail-flaky` を指定します。

[コマンド一覧](../cli.md) | [Bazel との連携](../bazel.md) | [CI の例](../../examples/ci/README.md) | [証明の範囲](../verification.md)
