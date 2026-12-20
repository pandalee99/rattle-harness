<img align="right" src="../assets/mark.svg" width="56" height="56" alt="">

# Rattle Harness

[English](../../README.md) | [简体中文](../../README.zh-CN.md) | [日本語](README.ja.md) | **한국어** | [Español](README.es.md) | [Français](README.fr.md) | [Deutsch](README.de.md) | [Português (Brasil)](README.pt-BR.md)

`rattle-test`는 Rattle 컴파일러가 만든 목록에서 테스트를 찾습니다.
기존 `#[test]` 함수와 Bazel의 `rattle_test` 타깃을 그대로 두고
테스트 하나를 골라 실행하거나 라이브러리의 증명만 검사할 수 있습니다.

## 저장된 보고서 읽기

저장소 최상위 디렉터리에서 Python 3.9 이상으로 실행하세요.
Windows에서는 `python3` 대신 `py -3`을 쓰면 됩니다. 컴파일러는 없어도 됩니다.

```sh
python3 host/rattle-test show examples/reports/ledger.json --all
python3 host/rattle-test show examples/reports/failures.json -k wrong_balance --show-output
```

첫 보고서에는 통과한 테스트 6개와 건너뛴 테스트 1개가 있습니다.
두 번째 예제는 [7번째 줄](../../examples/failures/src/lib.rt#L7)의 기댓값
`Some(8)`과 실제 값 `Some(9)`이 달라 실패했습니다.
`show`는 테스트를 다시 실행하지 않고 원래 종료 코드를 반환합니다.
`-k`로 표시할 항목을 좁혀도 두 번째 명령의 종료 코드는 1입니다.

## Linux에서 원장 예제 실행하기

테스트 실행과 증명 검사에는 x86-64-v3를 지원하는 Linux, Python 3.10 이상,
Bazel 9.3.1이 필요합니다. [설치 안내](../installation.md)에 따라
지정된 버전의 Rattle 소스와 컴파일러를 `../rattle`에 준비한 뒤
이 저장소로 돌아오세요.

```sh
scripts/build
export PATH="$PWD/build:$PATH"
target=//examples/ledger:ledger_test
rattle-test list "$target"
rattle-test run "$target" -j 4 --json build/run.json --junit build/run.xml
rattle-test verify //examples/ledger:ledger
```

[원장 예제](../../examples/ledger/src/lib.rt)의 영수증 테스트는 표준 출력에
`paid 9`를 씁니다. 다음 두 명령으로 영수증 출력을 확인하고, 평소에는
건너뛰는 금액 조합 테스트만 따로 실행할 수 있습니다.

```sh
rattle-test "$target" -k receipts --show-output
rattle-test "$target" --ignored
```

코드를 고친 뒤 `rattle-test rerun`으로 실패한 테스트만 다시 실행하세요.
CI에서 한 번 더 시도하되 재시도에서만 통과한 경우에도 작업을 실패로
처리하려면 `--retries 1 --fail-flaky`를 지정하세요.

[명령어](../cli.md) | [Bazel 연동](../bazel.md) | [CI 예제](../../examples/ci/README.md) | [증명 범위](../verification.md)
