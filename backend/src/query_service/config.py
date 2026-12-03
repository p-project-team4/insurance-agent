"""backend 설정값. 값은 이 파일 한 곳에서만 정하고, 환경변수로 덮어쓸 수 있다.

데이터 기간(DATA_START ~ DATA_END)
    실제 데이터의 월별 컬럼 범위 201806 ~ 202006 (25개월)과 같다.
    출처: agent/src/nl2sql_core/data/schema.py 의 YM_MONTHS.
    backend가 agent 패키지에 의존하지 않도록 import하지 않고 값만 맞춘다.
    데이터 기간이 바뀌면 schema.py 와 이 파일을 같이 고친다.

    덮어쓰기: QUERY_SERVICE_DATA_START=2018-06-01, QUERY_SERVICE_DATA_END=2020-06-30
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
