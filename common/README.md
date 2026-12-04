# insurance_common

backend(`query_service`), agent(`nl2sql_core`), `semantic_layer`가 같이 쓰는 공동 계약 패키지다.
`global`은 파이썬 예약어라 패키지 이름을 `insurance_common`으로 했다. Python 3.12 이상.

```bash
pip install -e ../common          # 다른 모듈 디렉터리에서
pip install -e ".[dev]" && pytest  # 이 디렉터리에서 (계약 테스트)
```

| 이름 | 내용 |
| --- | --- |
| `Month`, `Period`, `QueryIR` | 월 형식, 기간과 정규화된 조회 의도 |
| `Status` | 응답 상태 ANSWER/CLARIFY/BLOCK/ABSTAIN, 서버 오류 전용 ERROR |
| `InternalStatus` | 그래프 내부 신호 RESOLVED/RETRY/EXECUTED (응답에 안 나감) |
| `EngineStatus` | 엔진 반환 상태 EXECUTED/RETRY/CLARIFY/BLOCK/ABSTAIN |
| `ReasonCode` | 사유 코드 (`docs/status-criteria.md`) |
| `EmptyReason` | 결과 0건 원인 NO_DATA_IN_RANGE/NO_MATCH |
| `Scope` | 엔진 입력: 조회 허용 대상 (`allowed_join_sns`) |
| `EngineResult` | 엔진 반환 형식 (성공 EXECUTED, 결과 검증용 `total`/`total_column`) |

상태 변환표는 `src/insurance_common/contracts.py` 맨 위 docstring에 있다.

`tests/test_contracts.py`는 `nl2sql_core`가 설치돼 있으면 그쪽 `Status`·`EmptyReason`·`Scope` 값이
이 패키지와 맞는지 검사한다 (설치돼 있지 않으면 건너뜀).
