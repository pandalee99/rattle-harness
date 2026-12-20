<img align="right" src="../assets/mark.svg" width="56" height="56" alt="">

# Rattle Harness

[English](../../README.md) | [简体中文](../../README.zh-CN.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | **Português (Brasil)**

O `rattle-test` lê a lista de testes gerada pelo compilador Rattle.
Você pode executar um teste específico ou verificar as provas de uma
biblioteca sem alterar as funções `#[test]` nem os alvos `rattle_test`
do Bazel.

## Ler um relatório salvo

Na raiz do repositório, use o Python 3.9 ou mais recente. No Windows,
troque `python3` por `py -3`. Esta etapa dispensa o compilador.

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

O primeiro relatório mostra seis testes aprovados e um ignorado.
No segundo, a [asserção da linha 7](../../examples/failures/src/lib.rt#L7)
esperava `Some(8)` e recebeu `Some(9)`. A falha é intencional.
O comando `show` lê o relatório sem executar os testes e devolve o código
de saída original. No segundo exemplo, o código é 1 mesmo com o filtro `-k`.

## Testar o livro-caixa no Linux

Para compilar o projeto, executar os testes e verificar as provas, use
Linux com suporte a x86-64-v3, Python 3.10 ou mais recente e Bazel 9.3.1.
Siga as [instruções de instalação](../installation.md) para preparar a
revisão indicada do Rattle e o compilador em `../rattle`. Depois, volte
à raiz deste repositório.

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

No [livro-caixa](../../examples/ledger/src/lib.rt), o teste do recibo
escreve `paid 9` na saída padrão. O primeiro comando exibe o recibo.
O segundo executa apenas o teste ignorado por padrão, que compara mais
de um milhão de pares de valores.

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

Após corrigir o código, use `rattle-test rerun` para repetir apenas os
testes que falharam. Em CI, `--retries 1 --fail-flaky` permite uma nova
tentativa e mantém a falha da tarefa se algum teste só passar na segunda vez.

[Comandos](../cli.md) | [Bazel](../bazel.md) | [Exemplo de CI](../../examples/ci/README.md) | [Escopo da verificação](../verification.md)
