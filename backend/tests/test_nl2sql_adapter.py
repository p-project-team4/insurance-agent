"""nl2sql_core 엔진 어댑터(골격) 테스트. nl2sql_core가 없으면 건너뛴다."""

from __future__ import annotations

import pytest

pytest.importorskip("nl2sql_core.engine", reason="nl2sql_core 미설치 (pip install -e ../agent)")

from query_service.adapters.nl2sql import Nl2SqlEngineAdapter  # noqa: E402
from query_service.ports import EngineStatus, QueryIR, Scope  # noqa: E402

SCOPE = Scope(allowed_join_sns=frozenset({101}))
PERIOD = {"start": "2019-01", "end": "2019-12", "date_type": "accident_month"}


def ir(**kwargs) -> QueryIR:
    base = {"subject": "101", "metrics": ["claim_count"], "period": PERIOD}
    return QueryIR.model_validate({**base, **kwargs})


def test_compiles_and_executes_with_executor() -> None:
    calls = []

    def executor(sql, params):
        calls.append((sql, params))
        return [(3,)]

    r = Nl2SqlEngineAdapter(executor).run(ir(), SCOPE)
    assert r.status is EngineStatus.EXECUTED
    assert r.columns == ["claim_count"] and r.rows == [[3]]
    assert r.sql.startswith("SELECT") and 101 in r.params
    assert calls and r.empty_reason is None


def test_zero_rows_mark_no_match() -> None:
    r = Nl2SqlEngineAdapter(lambda sql, params: []).run(ir(), SCOPE)
    assert r.status is EngineStatus.EXECUTED
    assert r.empty_reason == "NO_MATCH"


def test_without_executor_raises_after_compile() -> None:
    with pytest.raises(NotImplementedError):
        Nl2SqlEngineAdapter().run(ir(), SCOPE)


@pytest.mark.parametrize(
    ("kwargs", "status", "code"),
    [
        ({"subject": "999"}, EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION"),
        ({"subject": "A"}, EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION"),
        ({"period": None}, EngineStatus.CLARIFY, "CLARIFY_NO_DATE_TYPE"),
        # 시맨틱 레이어 카탈로그 ID(demo_count)는 엔진 카탈로그에 없다 → 재해석 신호
        ({"metrics": ["demo_count"]}, EngineStatus.RETRY, "RETRY_COMPILE_FAILED"),
    ],
)
def test_compile_errors_become_engine_status(kwargs: dict, status, code: str) -> None:
    r = Nl2SqlEngineAdapter().run(ir(**kwargs), SCOPE)
    assert r.status is status
    assert r.reason_code == code
    assert r.rows == []
