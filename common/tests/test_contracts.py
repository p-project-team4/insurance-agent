"""공동 계약 테스트. nl2sql_core가 설치돼 있으면 그쪽 값이 공용 값과 맞는지도 본다."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from insurance_common import (
    RESPONSE_STATUSES,
    EmptyReason,
    EngineResult,
    EngineStatus,
    InternalStatus,
    ReasonCode,
    Scope,
    Status,
)


def test_response_and_internal_statuses_do_not_overlap() -> None:
    assert not {s.value for s in Status} & {s.value for s in InternalStatus}
    assert {s.value for s in RESPONSE_STATUSES} == {"ANSWER", "CLARIFY", "BLOCK", "ABSTAIN"}


def test_engine_status_values_come_from_shared_statuses() -> None:
    shared = {s.value for s in Status} | {s.value for s in InternalStatus}
    assert {s.value for s in EngineStatus} <= shared
    # 엔진은 ANSWER·ERROR를 돌려주지 않는다 (ANSWER는 결과 검증 후 backend가, ERROR는 예외)
    assert "ANSWER" not in {s.value for s in EngineStatus}
    assert "ERROR" not in {s.value for s in EngineStatus}


def test_engine_result_defaults_to_executed() -> None:
    r = EngineResult(columns=["n"], rows=[[1], [2]])
    assert r.status is EngineStatus.EXECUTED
    assert r.effective_row_count == 2
    assert EngineResult(row_count=10, truncated=True).effective_row_count == 10


def test_engine_result_rejects_unknown_fields_and_answer_status() -> None:
    with pytest.raises(ValidationError):
        EngineResult(unknown=1)
    with pytest.raises(ValidationError):
        EngineResult(status="ANSWER")


def test_reason_codes_are_prefixed_by_status() -> None:
    prefixes = ("BLOCK_", "ABSTAIN_", "CLARIFY_", "RETRY_")
    assert all(code.value.startswith(prefixes) for code in ReasonCode)


def test_scope_must_not_be_empty() -> None:
    assert Scope(allowed_join_sns=frozenset({1})).allowed_join_sns == {1}
    with pytest.raises(ValidationError):
        Scope(allowed_join_sns=frozenset())


# ---------------------------------------------------------------- nl2sql_core 와 값 대조
def _nl2sql():
    return pytest.importorskip("nl2sql_core.contracts", reason="nl2sql_core 미설치")


def test_nl2sql_status_values_are_shared_values() -> None:
    nl2sql = _nl2sql()
    shared = {s.value for s in Status} | {s.value for s in InternalStatus}
    assert {s.value for s in nl2sql.Status} <= shared


def test_nl2sql_empty_reason_matches() -> None:
    nl2sql = _nl2sql()
    assert {e.value for e in nl2sql.EmptyReason} == {e.value for e in EmptyReason}


def test_nl2sql_scope_has_same_fields() -> None:
    nl2sql = _nl2sql()
    assert set(nl2sql.Scope.model_fields) == set(Scope.model_fields)


def test_nl2sql_error_codes_are_shared_reason_codes() -> None:
    errors = pytest.importorskip("nl2sql_core.engine.errors", reason="nl2sql_core 미설치")
    codes = {errors.BLOCK_SCOPE_VIOLATION, errors.CLARIFY_NO_DATE_TYPE, errors.RETRY_COMPILE_FAILED}
    assert codes <= {c.value for c in ReasonCode}


def test_query_ir_wire_format_and_defaults():
    from insurance_common import QueryIR

    payload = {
        "subject": "101", "role": None, "metrics": [], "dimensions": [], "group_by": [],
        "period": {"start": "2019-01", "end": "2019-12", "date_type": "contract_start_month"},
    }
    ir = QueryIR(subject="101", period=payload["period"])
    assert ir.model_dump(mode="json") == payload
    assert QueryIR.model_validate_json(ir.model_dump_json()) == ir
    assert _nl2sql().QueryIR is QueryIR
