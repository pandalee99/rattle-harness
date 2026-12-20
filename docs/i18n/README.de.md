<img align="right" src="../assets/mark.svg" width="56" height="56" alt="">

# Rattle Harness

[English](../../README.md) | [简体中文](../../README.zh-CN.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md) | [Français](README.fr.md) | **Deutsch** | [Português (Brasil)](README.pt-BR.md)

`rattle-test` liest die Testliste des Rattle-Compilers. Du kannst einen
einzelnen Test ausführen oder die Beweise einer Bibliothek prüfen.
Deine `#[test]`-Funktionen und die Bazel-Ziele vom Typ `rattle_test`
bleiben unverändert.

## Einen gespeicherten Bericht lesen

Wechsle ins Stammverzeichnis des Projekts. Du brauchst Python ab 3.9,
aber keinen Compiler. Unter Windows ersetzt du `python3` durch `py -3`.

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

Im ersten Bericht sind sechs Tests bestanden und einer übersprungen.
Im zweiten Beispiel erwartet die [Prüfung in Zeile 7](../../examples/failures/src/lib.rt#L7)
absichtlich `Some(8)`, obwohl die Rechnung `Some(9)` ergibt. `show` liest
den Bericht, ohne Tests zu starten, und gibt den ursprünglichen Exitcode
zurück. Der zweite Befehl liefert auch mit dem Filter `-k` den Wert 1.

## Das Kassenbuch unter Linux testen

Um aus dem Quellcode zu bauen, Tests auszuführen und Beweise zu prüfen,
brauchst du Linux mit x86-64-v3, Python ab 3.10 und Bazel 9.3.1. Richte
die angegebene Rattle-Version samt Compiler nach der
[Installationsanleitung](../installation.md) in `../rattle` ein.
Wechsle dann in dieses Repository zurück.

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

Im [Kassenbuch](../../examples/ledger/src/lib.rt) schreibt der Test für
die Quittung `paid 9` auf die Standardausgabe. Der erste Befehl zeigt
die Quittung. Der zweite startet nur den sonst übersprungenen Test,
der über eine Million Kombinationen von Geldbeträgen prüft.

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

Nach einer Korrektur führt `rattle-test rerun` nur die fehlgeschlagenen
Tests erneut aus. In der CI erlaubt `--retries 1 --fail-flaky` einen
zweiten Versuch. Der Auftrag schlägt auch dann fehl, wenn ein Test erst
im zweiten Anlauf besteht.

[Befehle](../cli.md) | [Bazel](../bazel.md) | [CI-Beispiel](../../examples/ci/README.md) | [Umfang der Beweise](../verification.md)
