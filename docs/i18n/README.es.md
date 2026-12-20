<img align="right" src="../assets/mark.svg" width="56" height="56" alt="">

# Rattle Harness

[English](../../README.md) | [简体中文](../../README.zh-CN.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | **Español** | [Français](README.fr.md) | [Deutsch](README.de.md) | [Português (Brasil)](README.pt-BR.md)

`rattle-test` lee la lista de pruebas que genera el compilador de Rattle.
Permite ejecutar una prueba concreta o comprobar las demostraciones de
una biblioteca. Puedes conservar tus funciones `#[test]` y tus objetivos
`rattle_test` de Bazel.

## Leer un informe guardado

Desde la raíz del repositorio, usa Python 3.9 o posterior. En Windows,
sustituye `python3` por `py -3`. No necesitas el compilador.

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

El primer informe recoge seis pruebas superadas y una omitida. En el
segundo, la [aserción de la línea 7](../../examples/failures/src/lib.rt#L7)
esperaba `Some(8)`, pero obtuvo `Some(9)`. El error es intencionado.
`show` lee el informe sin ejecutar las pruebas y devuelve el código de
salida original. El segundo comando devuelve 1 aunque filtres con `-k`.

## Probar el libro de cuentas en Linux

Para ejecutar las pruebas y comprobar las demostraciones desde el código
fuente necesitas Linux con x86-64-v3, Python 3.10 o posterior y Bazel 9.3.1.
Sigue la [guía de instalación](../installation.md) para preparar en
`../rattle` la revisión indicada de Rattle y su compilador. Vuelve a la
raíz de este repositorio.

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

En el [libro de cuentas](../../examples/ledger/src/lib.rt), la prueba del
recibo escribe `paid 9` en la salida estándar. El primer comando muestra
el recibo. El segundo ejecuta solo la prueba que recorre más de un millón
de combinaciones de importes y que se omite de forma predeterminada.

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

Tras corregir un fallo, usa `rattle-test rerun` para repetir solo las
pruebas que fallaron. En CI, `--retries 1 --fail-flaky` permite un segundo
intento y mantiene el trabajo en estado fallido si hizo falta ese intento.

[Comandos](../cli.md) | [Bazel](../bazel.md) | [Ejemplo de CI](../../examples/ci/README.md) | [Alcance de la verificación](../verification.md)
