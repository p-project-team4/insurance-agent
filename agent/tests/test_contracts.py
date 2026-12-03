"""공동 계약 초안(contracts)의 형식 검사. DB 없이 돈다."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nl2sql_core.contracts import (
    EmptyReason,
    EngineResult,
    Period,
    QueryIR,
    Scope,
    Status,
)

# backend/src/query_service/ports.py 의 EngineResult 필드 (합의 전 초안과 맞추기 위한 목록)
BACKEND_ENGINE_RESULT_FIELDS = {
    "answer",
    "columns",
    "rows",
    "sql",
    "query_ir",
    "applied_rules",
    "scope",
    "validation",
    "empty_reason",
}


def test_status_values():
    assert {s.value for s in Status} == {"ANSWER", "CLARIFY", "BLOCK", "ABSTAIN", "RETRY"}


def test_empty_reason_values_match_backend():
    assert {e.name: e.value for e in EmptyReason} == {
        "NO_DATA_IN_RANGE": "NO_DATA_IN_RANGE",
        "NO_MATCH": "NO_MATCH",
    }


def test_engine_result_has_all_backend_fields():
    assert BACKEND_ENGINE_RESULT_FIELDS <= set(EngineResult.model_fields)


def test_engine_result_defaults():
    r = EngineResult(status=Status.ANSWER)
    assert r.answer == ""
    assert r.columns == [] and r.rows == [] and r.params == []
    assert r.row_count == 0 and r.truncated is False
    assert r.reason_code is None and r.empty_reason is None and r.sql is None
    assert r.elapsed_ms is None


def test_query_ir_fields_and_defaults():
    assert set(QueryIR.model_fields) == {
        "subject",
        "role",
        "metrics",
        "dimensions",
        "period",
        "group_by",
    }
    ir = QueryIR(subject="9000101")
    assert ir.role is None and ir.metrics == [] and ir.period is None


def test_query_ir_forbids_extra_and_bad_role():
    with pytest.raises(ValidationError):
        QueryIR(subject="1", limit=10)
    with pytest.raises(ValidationError):
        QueryIR(subject="1", role="police")


def test_period_validation():
    Period(start="2019-01", end="2019-01", date_type="accident_month")
    with pytest.raises(ValidationError):
        Period(start="2019-02", end="2019-01", date_type="accident_month")
    with pytest.raises(ValidationError):
        Period(start="2019-13", end="2019-14", date_type="accident_month")
    with pytest.raises(ValidationError):
        Period(start="2019-01", end="2019-02", date_type="other")
    with pytest.raises(ValidationError):
        Period(start="2019-01", end="2019-02", date_type="accident_month", x=1)


def test_scope_must_not_be_empty():
    assert Scope(allowed_join_sns=frozenset({1})).allowed_join_sns == frozenset({1})
    with pytest.raises(ValidationError):
        Scope(allowed_join_sns=frozenset())
