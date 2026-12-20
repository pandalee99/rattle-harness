<img align="right" src="../assets/mark.svg" width="56" height="56" alt="">

# Rattle Harness

[English](../../README.md) | [简体中文](../../README.zh-CN.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md) | **Français** | [Deutsch](README.de.md) | [Português (Brasil)](README.pt-BR.md)

`rattle-test` lit la liste des tests produite par le compilateur Rattle.
Vous pouvez lancer un seul test ou vérifier les preuves d’une bibliothèque
tout en conservant vos fonctions `#[test]` et vos cibles Bazel `rattle_test`.

## Lire un rapport existant

À la racine du dépôt, utilisez Python 3.9 ou une version ultérieure.
Sous Windows, remplacez `python3` par `py -3`. Le compilateur est facultatif
pour cette étape.

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

Le premier rapport indique six réussites et un test ignoré. Dans le second,
[l’assertion de la ligne 7](../../examples/failures/src/lib.rt#L7) attend
`Some(8)` et reçoit `Some(9)`. Cet échec est volontaire. La commande `show`
lit le rapport sans relancer les tests. Elle renvoie le code de sortie
d’origine, soit 1 pour le second exemple, même avec le filtre `-k`.

## Tester le livre de comptes sous Linux

Pour exécuter les tests et vérifier les preuves à partir des sources,
il faut Linux sur x86-64-v3, Python 3.10 ou une version ultérieure et
Bazel 9.3.1. Suivez le [guide d’installation](../installation.md) pour
placer la révision indiquée de Rattle et son compilateur dans `../rattle`.
Revenez à la racine de ce dépôt.

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

Dans le [livre de comptes](../../examples/ledger/src/lib.rt), le test
du reçu écrit `paid 9` sur la sortie standard. La première commande
affiche le reçu. La seconde lance uniquement le test ignoré par défaut,
qui compare plus d’un million de couples de montants.

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

Après une correction, utilisez `rattle-test rerun` pour ne relancer que
les tests en échec. En intégration continue, `--retries 1 --fail-flaky`
autorise un second essai et signale un échec même si cet essai réussit.

[Commandes](../cli.md) | [Bazel](../bazel.md) | [Intégration continue](../../examples/ci/README.md) | [Portée des preuves](../verification.md)
