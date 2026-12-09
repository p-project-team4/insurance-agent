"""backend 설정값. 값은 이 파일 한 곳에서만 정하고, 환경변수로 덮어쓸 수 있다.

데이터 기간(DATA_START ~ DATA_END)
    실제 데이터의 월별 컬럼 범위 201806 ~ 202006 (25개월)과 같다.
    출처: agent/src/nl2sql_core/data/schema.py 의 YM_MONTHS.
    backend가 agent 패키지에 의존하지 않도록 import하지 않고 값만 맞춘다.
    데이터 기간이 바뀌면 schema.py 와 이 파일을 같이 고친다.

    덮어쓰기: QUERY_SERVICE_DATA_START=2018-06-01, QUERY_SERVICE_DATA_END=2020-06-30

결과 검증·재해석
    ENABLE_RESULT_VALIDATION (기본 켜짐, QUERY_SERVICE_ENABLE_RESULT_VALIDATION=false로 끔)
    MAX_REINTERPRET_RETRIES = 2 (처음 포함 최대 3번 실행)
"""

from __future__ import annotations

import os
from datetime import date

DEFAULT_DATA_START = date(2018, 6, 1)
DEFAULT_DATA_END = date(2020, 6, 30)


def _date_from_env(name: str, default: date) -> date:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name}는 YYYY-MM-DD 형식이어야 합니다: {raw!r}") from exc


DATA_START: date = _date_from_env("QUERY_SERVICE_DATA_START", DEFAULT_DATA_START)
DATA_END: date = _date_from_env("QUERY_SERVICE_DATA_END", DEFAULT_DATA_END)

if DATA_START > DATA_END:
    raise ValueError(f"데이터 기간 시작({DATA_START})이 끝({DATA_END})보다 늦습니다.")


# ---------------------------------------------------------------- 결과 검증·재해석
def _bool_from_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name}는 true/false 중 하나여야 합니다: {raw!r}")


# 결과 검증 노드(validate_result) 켜기·끄기. 끄면 노드는 지나가기만 한다 (ablation 비교용).
# 덮어쓰기: QUERY_SERVICE_ENABLE_RESULT_VALIDATION=false
ENABLE_RESULT_VALIDATION: bool = _bool_from_env("QUERY_SERVICE_ENABLE_RESULT_VALIDATION", True)

# 재해석(RETRY) 최대 횟수. 처음 시도를 빼고 센다: 2면 처음 1번 + 재시도 2번 = 최대 3번 실행.
# 넘으면 ABSTAIN으로 끝낸다 (docs/status-criteria.md 의 ABSTAIN_RESULT_INVALID 등).
MAX_REINTERPRET_RETRIES: int = 2


# ---------------------------------------------------------------- 실제 엔진 DB 접속
def _positive_int_from_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name}는 양의 정수(초)여야 합니다: {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name}는 양의 정수(초)여야 합니다: {raw!r}")
    return value


# DB 접속 대기 시간(초). QUERY_SERVICE_ENGINE=nl2sql 일 때만 쓴다.
# 엔진 기본 실행기(PostgresExecutor)에 connect_timeout_seconds로 넘긴다 (#55).
# 덮어쓰기: QUERY_SERVICE_DB_CONNECT_TIMEOUT=10
DB_CONNECT_TIMEOUT_SECONDS: int = _positive_int_from_env("QUERY_SERVICE_DB_CONNECT_TIMEOUT", 5)
