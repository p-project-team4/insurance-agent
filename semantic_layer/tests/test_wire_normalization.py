"""Phase 6.2A regression tests for safe Wire normalization and strict rejection boundaries."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from insurance_common import QueryIR

from semantic_layer import SemanticRequest, resolve
from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.claude import _ClaudeIntent, claude_interpreter
from semantic_layer.intent import CalendarYear, IntentConditions
from semantic_layer.service import BUNDLED_CATALOG, INSURANCE_CATALOG


def _wire_body(**overrides):
    period = {
        "kind": "",
        "start": "",
        "end": "",
        "month": "",
        "year": 0,
        "value": 0,
    }
    period.update(overrides.pop("time_expression", {}))
    return {
        "status": "RESOLVED",
        "metrics": [],
        "dimensions": [],
        "group_by": [],
        "role": "",
        "time_expression": period,
        "time_dimension": "",
        "requires_input": False,
        "clarify_options": [],
        "changed_conditions": [],
        "pending_action": "",
        "inherit": [],
        "target_change": False,
        "clarification": "",
        "reason": "",
        "applied_rules": [],
        **overrides,
    }


def _resolve_wire(body, request, *, catalog_dir=INSURANCE_CATALOG):
    pytest.importorskip("anthropic")
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text=json.dumps(body))],
    )
    result = resolve(
        request,
        claude_interpreter("fixture", mock_data_only=True, client=client),
        catalog_dir=catalog_dir,
    )
    return result, client


# ---------------------------------------------------------------- NEW-06: unused_period_field
def test_wire_period_normalizes_pr80_month_with_matching_start_and_year():
    """Observed PR #80 live Claude output: kind='month' with redundant start and year."""
    body = _wire_body(
        metrics=["demo_count"],
        time_expression={
            "kind": "month",
            "start": "2025-01",
            "end": "",
            "month": "2025-01",
            "year": 2025,
            "value": 0,
        },
        applied_rules=["demo_scope"],
    )
    dto = _ClaudeIntent.model_validate_json(json.dumps(body), strict=True)
    canonical = dto.canonicalized(None)
    assert canonical.time_expression.model_dump() == {
        "kind": "month",
        "start": "",
        "end": "",
        "month": "2025-01",
        "year": 0,
        "value": 0,
    }
    assert canonical.canonicalized(None) == canonical

    req = SemanticRequest(
        question="2025년 1월 합성 사고 건수는?",
        target_id="demo-A",
        data_reference_month="2025-01",
    )
    body_with_dim = {**body, "time_dimension": "accident_month"}
    result, _ = _resolve_wire(body_with_dim, req, catalog_dir=BUNDLED_CATALOG)
    assert result.status == "RESOLVED"
    assert result.query_ir.metrics == ["demo_count"]
    assert result.query_ir.period.start == "2025-01"


def test_wire_period_normalizes_baseline_c4_year_with_matching_bounds():
    """Observed Baseline C4 live Claude output: kind='year' with redundant 01..12 bounds."""
    body = _wire_body(
        metrics=["accident_count"],
        group_by=["accident_month"],
        time_expression={
            "kind": "year",
            "start": "2019-01",
            "end": "2019-12",
            "month": "",
            "year": 2019,
            "value": 0,
        },
    )
    req = SemanticRequest(
        question="2019년 사고 건수를 월별로 보여줘.", target_id="101"
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RESOLVED"
    assert result.query_ir.period.start == "2019-01"
    assert result.query_ir.period.end == "2019-12"


def test_wire_period_normalizes_same_year_range_with_matching_year():
    body = _wire_body(
        metrics=["claim_count"],
        time_expression={
            "kind": "range",
            "start": "2019-03",
            "end": "2019-05",
            "month": "",
            "year": 2019,
            "value": 0,
        },
    )
    req = SemanticRequest(
        question="2019년 3월부터 5월까지 청구 건수는?", target_id="101"
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RESOLVED"
    assert (result.query_ir.period.start, result.query_ir.period.end) == (
        "2019-03",
        "2019-05",
    )


@pytest.mark.parametrize(
    "period",
    [
        {"kind": "month", "month": "2018-09", "year": 2019},
        {"kind": "month", "month": "2018-09", "start": "2018-08"},
        {"kind": "year", "year": 2019, "start": "2018-01", "end": "2019-12"},
        {"kind": "year", "year": 2019, "start": "2019-01", "end": "2019-06"},
        {"kind": "year", "year": 2019, "start": "2019-01", "end": ""},
        {"kind": "range", "start": "2018-03", "end": "2019-05", "year": 2019},
        {"kind": "range", "start": "2019-03", "end": "2019-05", "year": 2018},
    ],
)
def test_wire_period_rejects_contradictory_period_fields(period):
    body = _wire_body(metrics=["claim_count"], time_expression=period)
    req = SemanticRequest(question="2019년 청구 건수는?", target_id="101")
    result, _ = _resolve_wire(body, req)
    assert result.status == "RETRY"
    assert result.query_ir is None
    assert "unused_period_field" in result.reason


# ---------------------------------------------------------------- stop_has_conditions (B2)
def test_wire_abstain_with_stray_conditions_normalizes_safely_b2():
    """Observed Candidate B2 live Claude output: ABSTAIN + stray time_expression."""
    body = _wire_body(
        status="ABSTAIN",
        reason="순지급액은 제공하지 않는 지표입니다.",
        time_expression={"kind": "year", "year": 2019},
        metrics=["paid_amount_sum"],
    )
    req = SemanticRequest(question="2019년 순지급액은?", target_id="101")
    result, _ = _resolve_wire(body, req)
    assert result.status == "ABSTAIN"
    assert result.query_ir is None
    assert result.pending_conditions is None
    assert result.reason


def test_wire_block_with_stray_conditions_normalizes_without_executing():
    body = _wire_body(
        status="BLOCK",
        target_change=True,
        reason="선택한 조사 대상만 조회할 수 있습니다.",
        metrics=["claim_count"],
        time_expression={"kind": "year", "year": 2019},
        inherit=["role"],
    )
    req = SemanticRequest(question="2019년 옆 사람 청구 건수는?", target_id="101")
    result, _ = _resolve_wire(body, req)
    assert result.status == "BLOCK"
    assert result.query_ir is None
    assert result.pending_conditions is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "ABSTAIN", "reason": "", "metrics": ["claim_count"]},
        {"status": "BLOCK", "reason": "   ", "metrics": ["claim_count"]},
        {"status": "ABSTAIN", "reason": "미지원", "target_change": True},
        {"status": "ABSTAIN", "reason": "미지원", "clarification": "어느 쪽인가요?"},
        {"status": "ABSTAIN", "reason": "미지원", "clarify_options": ["지급액"]},
    ],
)
def test_wire_malformed_stop_outputs_still_retry(overrides):
    body = _wire_body(**overrides)
    req = SemanticRequest(question="2019년 청구 건수는?", target_id="101")
    result, _ = _resolve_wire(body, req)
    assert result.status == "RETRY"
    assert result.query_ir is None


# ---------------------------------------------------------------- clarify_requires_question (B4/B5)
def test_wire_clarify_with_valid_question_and_extra_reason_normalizes_b5():
    """Observed Candidate B5 / Base B4 live output: CLARIFY with both clarification and reason."""
    body = _wire_body(
        status="CLARIFY",
        clarification="부지급 청구 건수 대신 전체 청구 건수로 조회할까요?",
        reason="부지급 청구 조건이 카탈로그에 없음",
    )
    req = SemanticRequest(question="부지급 청구 건수를 알려줘.", target_id="101")
    result, _ = _resolve_wire(body, req)
    # Candidate B5 is caught by deterministic unsupported_request -> ABSTAIN (not RETRY!).
    assert result.status == "ABSTAIN"
    assert result.query_ir is None

    # Regular CLARIFY with extra reason normalizes cleanly to CLARIFY preserving clarification.
    body_regular = _wire_body(
        status="CLARIFY",
        clarification="어느 기간을 조회할까요?",
        reason="기간 미지정",
        metrics=["claim_count"],
        requires_input=True,
    )
    req_regular = SemanticRequest(question="청구 건수를 알려줘.", target_id="101")
    result_regular, _ = _resolve_wire(body_regular, req_regular)
    assert result_regular.status == "CLARIFY"
    assert result_regular.clarification == "어느 기간을 조회할까요?"
    assert result_regular.reason is None


def test_wire_clarify_with_blank_question_and_reason_still_retries():
    body = _wire_body(status="CLARIFY", clarification="   ", reason="설명만 있음")
    req = SemanticRequest(question="청구 건수를 알려줘.", target_id="101")
    result, _ = _resolve_wire(body, req)
    assert result.status == "RETRY"
    assert "clarify_requires_question" in result.reason


# ---------------------------------------------------------------- pending_action schema & conservative inference
def test_claude_schema_disallows_empty_pending_action_when_pending_active():
    pending = PendingClarification(
        target_id="101",
        original_question="2018년에 직접 수령한 보험금은?",
        prompt=ClarificationPrompt(
            message="대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?"
        ),
        conditions=IntentConditions(
            time_expression=CalendarYear(kind="year", year=2018),
            needs_payment_scope_consent=True,
        ),
    )
    req = SemanticRequest(
        question="대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        target_id="101",
        pending_clarification=pending,
    )
    body = _wire_body(
        status="RESOLVED",
        metrics=["paid_amount_sum"],
        time_expression={"kind": "year", "year": 2018},
        time_dimension="payment_month",
        pending_action="continue",
    )
    result, client = _resolve_wire(body, req)
    assert result.status == "RESOLVED"
    schema = client.messages.create.call_args.kwargs["output_config"]["format"]["schema"]
    assert schema["properties"]["pending_action"]["enum"] == [
        "continue",
        "new_question",
        "cancel",
    ]


def test_missing_pending_action_recovers_explicit_scope_consent_c1_t3():
    """Observed Candidate C1.T3: explicit scope acceptance with omitted pending_action."""
    pending = PendingClarification(
        target_id="101",
        original_question="2018년에 직접 수령한 보험금은?",
        prompt=ClarificationPrompt(
            message="대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?"
        ),
        conditions=IntentConditions(
            time_expression=CalendarYear(kind="year", year=2018),
            time_dimension="payment_month",
            needs_payment_scope_consent=True,
        ),
    )
    req = SemanticRequest(
        question="대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        target_id="101",
        pending_clarification=pending,
    )
    body = _wire_body(
        status="RESOLVED",
        metrics=["paid_amount_sum"],
        time_expression={"kind": "year", "year": 2018},
        time_dimension="payment_month",
        pending_action="",
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RESOLVED"
    assert result.query_ir.metrics == ["paid_amount_sum"]
    assert result.query_ir.period.date_type == "payment_month"


def test_missing_pending_action_recovers_period_fragment_under_scope_c2_t2():
    """Observed Baseline C2.T2: bare period reply under pending scope consent."""
    pending = PendingClarification(
        target_id="101",
        original_question="2018년에 직접 수령한 보험금은?",
        prompt=ClarificationPrompt(
            message="대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?"
        ),
        conditions=IntentConditions(
            time_expression=CalendarYear(kind="year", year=2018),
            needs_payment_scope_consent=True,
        ),
    )
    req = SemanticRequest(
        question="2019년",
        target_id="101",
        pending_clarification=pending,
    )
    body = _wire_body(
        status="CLARIFY",
        clarification="대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?",
        time_expression={"kind": "year", "year": 2019},
        pending_action="",
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "CLARIFY"
    assert result.pending_conditions.time_expression == CalendarYear(kind="year", year=2019)
    assert result.pending_conditions.needs_payment_scope_consent is True


def test_missing_pending_action_does_not_default_to_continue_for_ambiguous_new_query():
    """Never blindly default missing pending_action to continue on ambiguous utterances."""
    pending = PendingClarification(
        target_id="101",
        original_question="청구 건수는?",
        prompt=ClarificationPrompt(message="어느 기간을 조회할까요?", requires_input=True),
        conditions=IntentConditions(metrics=["claim_count"]),
    )
    req = SemanticRequest(
        question="다른 조건으로 사고와 지급액을 비교해 볼까?",
        target_id="101",
        pending_clarification=pending,
    )
    body = _wire_body(
        status="CLARIFY",
        clarification="어떤 조건으로 조회할까요?",
        pending_action="",
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RETRY"
    assert "미결 질문의 답인지 새 질문인지" in result.reason


# ---------------------------------------------------------------- inherit_changed (D2)
def test_inherit_changed_overlap_normalizes_d2_incompatible_metric_basis_switch():
    """Observed Candidate D2: '같은 기간의 사고 건수는?' with inherit & changed time_dimension."""
    previous = QueryIR(
        subject="101",
        metrics=["paid_amount_sum"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
    )
    req = SemanticRequest(
        question="같은 기간의 사고 건수는?",
        target_id="101",
        previous_ir=previous,
    )
    body = _wire_body(
        status="RESOLVED",
        metrics=["accident_count"],
        time_expression={"kind": "range", "start": "2019-01", "end": "2019-12"},
        time_dimension="accident_month",
        inherit=["time_dimension"],
        changed_conditions=["metrics", "time_dimension"],
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RESOLVED"
    assert result.query_ir == QueryIR(
        subject="101",
        metrics=["accident_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )


def test_inherit_changed_overlap_normalizes_when_utterance_explicitly_grounds_change():
    previous = QueryIR(
        subject="101",
        role="insured",
        metrics=["accident_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )
    req = SemanticRequest(
        question="피해자 역할로 바꿔 줘",
        target_id="101",
        previous_ir=previous,
    )
    body = _wire_body(
        status="RESOLVED",
        role="victim",
        inherit=["metrics", "role", "time_dimension"],
        changed_conditions=["role"],
        time_expression={"kind": "inherit"},
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RESOLVED"
    assert result.query_ir.role == "victim"


def test_inherit_changed_overlap_still_retries_without_utterance_evidence():
    """A differing value alone must NOT confirm a change without utterance/context evidence."""
    previous = QueryIR(
        subject="101",
        role="insured",
        metrics=["accident_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )
    req = SemanticRequest(
        question="같은 기간의 청구 건수는?",
        target_id="101",
        previous_ir=previous,
    )
    body = _wire_body(
        status="RESOLVED",
        metrics=["claim_count"],
        role="victim",  # NOT mentioned in utterance!
        inherit=["role", "time_dimension"],
        changed_conditions=["metrics", "role"],
        time_expression={"kind": "inherit"},
    )
    result, _ = _resolve_wire(body, req)
    assert result.status == "RETRY"
    assert result.query_ir is None
    assert "role [inherit_changed]" in result.reason
