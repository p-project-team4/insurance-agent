"""Phase 6.3 Semantic Layer tests: Option A relative period, data_start_month, D1/D3 prompt & Korean options, and redaction."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from insurance_common import Period, QueryIR

from semantic_layer import SemanticRequest, resolve
from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.claude import _ClaudeIntent, claude_interpreter
from semantic_layer.grounding import CatalogGrounding
from semantic_layer.intent import (
    CalendarMonth,
    CalendarYear,
    IntentConditions,
    RecentMonths,
    RelativePeriod,
    period_expressions_match,
)
from semantic_layer.prompt import build_prompt
from semantic_layer.service import (
    INSURANCE_CATALOG,
    load_catalog,
    redact_target_mentions,
)

TODAY_2026 = date(2026, 12, 9)
DATA_REF = "2020-06"
DATA_START = "2018-06"


# ---------------------------------------------------------------- P0: Relative Period Option A
def test_period_expressions_match_rejects_data_reference_month_for_current_date_symbols():
    """period_expressions_match() must NOT accept data_reference_month bounds for this_month/this_year/last_year."""
    assert not period_expressions_match(
        RelativePeriod(kind="last_year"),
        CalendarYear(kind="year", year=2019),
        data_reference_month=DATA_REF,
        today=TODAY_2026,
    )
    assert not period_expressions_match(
        RelativePeriod(kind="this_year"),
        CalendarYear(kind="year", year=2020),
        data_reference_month=DATA_REF,
        today=TODAY_2026,
    )
    assert not period_expressions_match(
        RelativePeriod(kind="this_month"),
        CalendarMonth(kind="month", month="2020-06"),
        data_reference_month=DATA_REF,
        today=TODAY_2026,
    )
    assert period_expressions_match(
        RelativePeriod(kind="last_year"),
        RelativePeriod(kind="last_year"),
        data_reference_month=DATA_REF,
        today=TODAY_2026,
    )
    assert period_expressions_match(
        RecentMonths(kind="recent_months", value=3),
        RecentMonths(kind="recent_months", value=3),
        data_reference_month=DATA_REF,
        today=TODAY_2026,
    )


@pytest.mark.parametrize(
    ("question", "model_expr", "expected_bounds", "expected_basis"),
    [
        (
            "작년 사고 건수 알려줘.",
            {"kind": "last_year"},
            ("2025-01", "2025-12"),
            "current_date=2026-12-09",
        ),
        (
            "올해 사고 건수 알려줘.",
            {"kind": "this_year"},
            ("2026-01", "2026-12"),
            "current_date=2026-12-09",
        ),
        (
            "이번 달 사고 건수 알려줘.",
            {"kind": "this_month"},
            ("2026-12", "2026-12"),
            "current_date=2026-12-09",
        ),
        (
            "최근 3개월 사고 건수 알려줘.",
            {"kind": "recent_months", "value": 3},
            ("2020-04", "2020-06"),
            "data_reference_month=2020-06",
        ),
    ],
)
def test_relative_period_option_a_when_today_differs_from_data_reference_month(
    question, model_expr, expected_bounds, expected_basis
):
    req = SemanticRequest(
        question=question,
        target_id="9000101",
        data_reference_month=DATA_REF,
        data_start_month=DATA_START,
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": model_expr,
            }
        ),
        today=TODAY_2026,
    )
    assert res.status == "RESOLVED"
    assert res.query_ir is not None
    assert (res.query_ir.period.start, res.query_ir.period.end) == expected_bounds
    assert res.time_basis == expected_basis
    assert "relative_time_reference" in res.default_rules


@pytest.mark.parametrize(
    ("question", "wrong_calendar_expr"),
    [
        ("작년 사고 건수 알려줘.", {"kind": "year", "year": 2019}),
        ("작년 사고 건수 알려줘.", {"kind": "year", "year": 2025}),
        ("올해 사고 건수 알려줘.", {"kind": "year", "year": 2020}),
        ("이번 달 사고 건수 알려줘.", {"kind": "month", "month": "2020-06"}),
    ],
)
def test_relative_period_calendar_calculation_returns_retry_and_no_ir(
    question, wrong_calendar_expr
):
    """When user asks 작년/올해/이번 달, model computing calendar year/month MUST RETRY (never emit wrong IR)."""
    req = SemanticRequest(
        question=question,
        target_id="9000101",
        data_reference_month=DATA_REF,
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": wrong_calendar_expr,
            }
        ),
        today=TODAY_2026,
    )
    assert res.status == "RETRY"
    assert res.query_ir is None
    assert "심볼" in (res.reason or "")


def test_same_period_inherits_previous_confirmed_period_when_today_differs():
    prev = QueryIR(
        subject="9000101",
        metrics=["paid_amount_sum"],
        period=Period(start="2019-01", end="2019-12", date_type="payment_month"),
    )
    req = SemanticRequest(
        question="같은 기간의 사고 건수는?",
        target_id="9000101",
        data_reference_month=DATA_REF,
        previous_ir=prev,
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "inherit"},
            }
        ),
        today=TODAY_2026,
    )
    assert res.status == "RESOLVED"
    assert (res.query_ir.period.start, res.query_ir.period.end) == ("2019-01", "2019-12")
    assert res.time_basis == "previous_ir"


# ---------------------------------------------------------------- P0: data_start_month Contract
def test_all_available_period_uses_trusted_data_start_month_and_never_hardcodes():
    # 1. With trusted data_start_month metadata -> resolves to exact available range
    req_with_meta = SemanticRequest(
        question="전체 기간 사고 건수를 알려줘.",
        target_id="9000101",
        data_reference_month=DATA_REF,
        data_start_month=DATA_START,
    )
    res_ok = resolve(
        req_with_meta,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "all_available"},
            }
        ),
        today=TODAY_2026,
    )
    assert res_ok.status == "RESOLVED"
    assert (res_ok.query_ir.period.start, res_ok.query_ir.period.end) == (
        "2018-06",
        "2020-06",
    )
    assert res_ok.time_basis == "available_range=2018-06..2020-06"
    assert "relative_time_reference" in res_ok.default_rules

    # 2. Without data_start_month metadata -> CLARIFY (never hardcode or guess 2018-06!)
    req_no_meta = SemanticRequest(
        question="전체 기간 사고 건수를 알려줘.",
        target_id="9000101",
        data_reference_month=DATA_REF,
        data_start_month=None,
    )
    res_clarify = resolve(
        req_no_meta,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "all_available"},
            }
        ),
        today=TODAY_2026,
    )
    assert res_clarify.status == "CLARIFY"
    assert res_clarify.query_ir is None

    # 3. Model emitting all_available when user did NOT ask for full range -> blocked (CLARIFY)
    res_hallucinated = resolve(
        SemanticRequest(
            question="지급조사된 청구가 몇 건이야?",
            target_id="9000101",
            data_reference_month=DATA_REF,
            data_start_month=DATA_START,
        ),
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["investigated_claim_count"],
                "time_expression": {"kind": "all_available"},
            }
        ),
        today=TODAY_2026,
    )
    assert res_hallucinated.status == "CLARIFY"
    assert res_hallucinated.query_ir is None


def test_claude_wire_all_available_period_parses_cleanly():
    raw = {
        "status": "RESOLVED",
        "metrics": ["accident_count"],
        "dimensions": [],
        "group_by": [],
        "role": "",
        "time_expression": {
            "kind": "all_available",
            "start": "",
            "end": "",
            "month": "",
            "year": 0,
            "value": 0,
        },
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
    }
    intent = _ClaudeIntent.model_validate_json(
        json.dumps(raw, ensure_ascii=False), strict=True
    ).to_domain()
    assert intent.time_expression == RelativePeriod(kind="all_available")


# ---------------------------------------------------------------- P0: Target Redaction & Feedback Masking
def test_redact_target_mentions_masks_labeled_particle_and_bare_target_without_touching_dates():
    assert (
        redact_target_mentions("대상자 9000101의 2019년 사고 건수", "9000101")
        == "선택한 조사 대상의 2019년 사고 건수"
    )
    assert (
        redact_target_mentions("9000101 2019년 사고 건수", "9000101")
        == "선택한 조사 대상 2019년 사고 건수"
    )
    assert (
        redact_target_mentions("9000101이 피보험자로 낸 2019년 사고", "9000101")
        == "선택한 조사 대상이 피보험자로 낸 2019년 사고"
    )
    assert redact_target_mentions("대상: 9000101.", "9000101") == "선택한 조사 대상."
    assert (
        redact_target_mentions("조회 확인 (9000101)", "9000101")
        == "조회 확인 (선택한 조사 대상)"
    )
    # Must NOT alter dates or unrelated counters even if target_id is short
    assert redact_target_mentions("2019년 1월 1번 1건", "1") == "2019년 1월 1번 1건"


def test_claude_interpreter_redacts_target_id_on_non_pending_and_feedback():
    pytest.importorskip("anthropic")
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(
                type="text",
                text=json.dumps(
                    {
                        "status": "RESOLVED",
                        "metrics": ["accident_count"],
                        "dimensions": [],
                        "group_by": [],
                        "role": "",
                        "time_expression": {
                            "kind": "year",
                            "start": "",
                            "end": "",
                            "month": "",
                            "year": 2019,
                            "value": 0,
                        },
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
                    },
                    ensure_ascii=False,
                ),
            )
        ],
    )
    interp = claude_interpreter("test-model", mock_data_only=True, client=client)
    req = SemanticRequest(
        question="9000101 2019년 사고 건수 알려줘",
        target_id="9000101",
        feedback=["9000101의 기간을 다시 확인하세요"],
    )
    res = resolve(req, interp, today=TODAY_2026)
    assert res.status == "RESOLVED"
    sent_payload = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "9000101" not in sent_payload
    assert "선택한 조사 대상" in sent_payload


# ---------------------------------------------------------------- D1/D3 Prompt & Korean Option Labels
def test_display_clarify_options_converts_catalog_ids_and_preserves_selection_semantics():
    catalog = load_catalog(INSURANCE_CATALOG)
    grounding = CatalogGrounding(catalog)

    assert grounding.display_clarify_options(["accident_month", "payment_month"]) == [
        "사고발생월 기준",
        "지급월 기준",
    ]
    assert grounding.display_clarify_options(["accident_count", "paid_amount_sum"]) == [
        "보험 사고 건수",
        "기록된 보험금 지급액 합계",
    ]
    assert grounding.display_clarify_options(["insured", "victim"]) == [
        "피보험자",
        "피해자",
    ]
    assert grounding.display_clarify_options(
        ["사고발생월 (accident_month)", "payment_month 기준"]
    ) == ["사고발생월", "지급월 기준"]

    # Round-trip selection semantics: choosing "1번" on formatted options resolves accurately
    t1 = resolve(
        SemanticRequest(question="2019년 지급액 합계는?", target_id="9000101"),
        Mock(
            return_value={
                "status": "CLARIFY",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2019},
                "clarification": "사고발생월과 지급월 중 어느 기준으로 조회할까요?",
                "clarify_options": ["accident_month", "payment_month"],
            }
        ),
        today=date(2020, 6, 30),
    )
    assert t1.status == "CLARIFY"
    assert t1.clarify_options == ["사고발생월 기준", "지급월 기준"]

    pending = PendingClarification(
        target_id="9000101",
        original_question="2019년 지급액 합계는?",
        prompt=ClarificationPrompt(
            message=t1.clarification, options=t1.clarify_options
        ),
        conditions=t1.pending_conditions or IntentConditions(),
    )
    t2 = resolve(
        SemanticRequest(
            question="1번", target_id="9000101", pending_clarification=pending
        ),
        Mock(
            return_value={
                "status": "RESOLVED",
                "pending_action": "continue",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "accident_month",
            }
        ),
        today=date(2020, 6, 30),
    )
    assert t2.status == "RESOLVED"
    assert t2.query_ir.period.date_type == "accident_month"


def test_prompt_contains_d1_d3_and_relative_period_guidance():
    prompt = build_prompt(load_catalog(INSURANCE_CATALOG))
    assert "일반 '지급액'" in prompt
    assert "카탈로그 기본 기준월을 우선 사용" in prompt
    assert "내부 카탈로그 영문 ID를 노출하지 말고" in prompt
    assert "RelativePeriod 심볼(this_year, last_year, this_month)" in prompt
    assert "all_available" in prompt


def test_judge_disputed_slots_extra_condition_preserves_metrics_and_origins():
    cond = IntentConditions(
        metrics=["paid_amount_sum"],
        role="victim",
        time_dimension="payment_month",
        time_expression=CalendarYear(kind="year", year=2019),
        origins={
            "metrics": "explicit",
            "role": "explicit",
            "time_dimension": "explicit",
            "time_expression": "explicit",
        },
        needs_payment_scope_consent=False,
    )
    after = cond.invalidate(["EXTRA_CONDITION"])
    assert after.metrics == ["paid_amount_sum"]
    assert after.origins["metrics"] == "explicit"
    assert after.time_expression == CalendarYear(kind="year", year=2019)
    assert after.origins["time_expression"] == "explicit"
    assert after.role is None
    assert after.time_dimension is None
    assert "role" not in after.origins
    assert "time_dimension" not in after.origins
    assert after.needs_payment_scope_consent is False
