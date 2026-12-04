"""공동 계약 사용 검사. 상태·결과·범위는 공용 패키지(insurance_common)와 같은 객체여야 한다."""

from __future__ import annotations

import insurance_common
import pytest
from pydantic import ValidationError

from nl2sql_core import contracts
from nl2sql_core.contracts import Period, QueryIR


def test_shared_names_are_the_common_objects():
    for name in ("Status", "EngineStatus", "EmptyReason", "EngineResult", "Scope", "ReasonCode"):
        assert getattr(contracts, name) is getattr(insurance_common, name)


def test_engine_status_values():
    assert {s.value for s in contracts.EngineStatus} == {
        "EXECUTED",
        "RETRY",
        "CLARIFY",
        "BLOCK",
        "ABSTAIN",
    }


def test_empty_reason_values():
    assert {e.value for e in contracts.EmptyReason} == {"NO_DATA_IN_RANGE", "NO_MATCH"}


def test_engine_result_defaults_to_executed():
    r = contracts.EngineResult()
    assert r.status is contracts.EngineStatus.EXECUTED
    assert r.answer == "" and r.row_count is None and r.total is None
    with pytest.raises(ValidationError):
        contracts.EngineResult(status="ANSWER")


def test_engine_reason_codes_match_shared_values():
    from nl2sql_core.engine import errors

    shared = {c.value for c in contracts.ReasonCode}
    for code in (
        errors.BLOCK_SCOPE_VIOLATION,
        errors.CLARIFY_NO_DATE_TYPE,
        errors.RETRY_COMPILE_FAILED,
        errors.ABSTAIN_OUT_OF_RANGE,
    ):
        assert code in shared
    # 공용 ReasonCode 에 추가 요청 예정인 코드
    assert errors.RETRY_PRECHECK_FAILED == "RETRY_PRECHECK_FAILED"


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
    from nl2sql_core.contracts import Scope

    assert Scope(allowed_join_sns=frozenset({1})).allowed_join_sns == frozenset({1})
    with pytest.raises(ValidationError):
        Scope(allowed_join_sns=frozenset())
