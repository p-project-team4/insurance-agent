"""Phase 6.2C regression tests: period hallucination (B6), convergence (C5.T3), C1.T2, and NEW-02."""

from datetime import date
from unittest.mock import Mock

import pytest
from insurance_common import QueryIR

from semantic_layer import SemanticRequest, resolve
from semantic_layer.clarification import (
    ClarificationPrompt,
    PendingClarification,
    explicit_period,
)
from semantic_layer.intent import CalendarYear, IntentConditions, MonthRange


# ---------------------------------------------------------------- 5.1 Period Hallucination (B6)
@pytest.mark.parametrize(
    ("question", "hallucinated_period"),
    [
        ("지급조사된 청구가 몇 건이야?", {"kind": "month", "month": "2020-06"}),
        ("지급조사된 청구가 몇 건이야?", {"kind": "year", "year": 2020}),
        ("지급조사된 청구가 몇 건이야?", {"kind": "year", "year": 2019}),
        ("지급조사된 청구가 몇 건이야?", {"kind": "recent_months", "value": 6}),
        ("사고월 기준으로 지급조사된 청구가 몇 건이야?", {"kind": "month", "month": "2020-06"}),
        ("지급월별로 지급액 합계 알려줘.", {"kind": "month", "month": "2020-06"}),
        ("전체 기간 지급조사된 청구가 몇 건이야?", {"kind": "month", "month": "2020-06"}),
    ],
)
def test_b6_period_hallucination_is_blocked_and_turns_into_period_clarify(
    question, hallucinated_period
):
    """B6: data_reference_month or arbitrary period without utterance basis MUST CLARIFY."""
    req = SemanticRequest(
        question=question,
        target_id="101",
        data_reference_month="2020-06",
    )
    output = {
        "status": "RESOLVED",
        "metrics": ["investigated_claim_count"],
        "time_expression": hallucinated_period,
        "time_dimension": "payment_month",
    }
    result = resolve(req, Mock(return_value=output), today=date(2020, 6, 30))
    assert result.status == "CLARIFY"
    assert result.query_ir is None
    assert result.pending_conditions is not None
    assert result.pending_conditions.metrics == ["investigated_claim_count"]
    assert result.pending_conditions.time_expression is None
    if "사고월 기준" not in question:
        assert result.pending_conditions.time_dimension is None


@pytest.mark.parametrize(
    ("question", "period", "expected_bounds"),
    [
        # Explicitly requesting the same month as data_reference_month MUST NOT be blocked!
        (
            "2020년 6월 지급조사된 청구가 몇 건이야?",
            {"kind": "month", "month": "2020-06"},
            ("2020-06", "2020-06"),
        ),
        (
            "2020-06 지급조사된 청구가 몇 건이야?",
            {"kind": "month", "month": "2020-06"},
            ("2020-06", "2020-06"),
        ),
        (
            "2020.06 지급조사된 청구가 몇 건이야?",
            {"kind": "month", "month": "2020-06"},
            ("2020-06", "2020-06"),
        ),
        (
            "이번 달 지급조사된 청구가 몇 건이야?",
            {"kind": "this_month"},
            ("2020-06", "2020-06"),
        ),
        (
            "최근 1개월 지급조사된 청구가 몇 건이야?",
            {"kind": "recent_months", "value": 1},
            ("2020-06", "2020-06"),
        ),
        # Free-form period expressions (not restricted to a narrow allowlist) MUST pass!
        (
            "2019년 1분기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-03"},
            ("2019-01", "2019-03"),
        ),
        (
            "작년 상반기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-06"},
            ("2019-01", "2019-06"),
        ),
    ],
)
def test_explicit_or_relative_period_including_reference_month_is_allowed(
    question, period, expected_bounds
):
    metric = "investigated_claim_count" if "지급조사" in question else "accident_count"
    req = SemanticRequest(
        question=question,
        target_id="101",
        data_reference_month="2020-06",
    )
    output = {
        "status": "RESOLVED",
        "metrics": [metric],
        "time_expression": period,
    }
    result = resolve(req, Mock(return_value=output), today=date(2020, 6, 30))
    assert result.status == "RESOLVED"
    assert (result.query_ir.period.start, result.query_ir.period.end) == expected_bounds


def test_followup_without_date_rejects_hallucinated_period_differing_from_previous():
    previous = QueryIR(
        subject="101",
        metrics=["paid_amount_sum"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
    )
    req = SemanticRequest(
        question="지급조사된 청구가 몇 건이야?",
        target_id="101",
        data_reference_month="2020-06",
        previous_ir=previous,
    )
    output = {
        "status": "RESOLVED",
        "metrics": ["investigated_claim_count"],
        "time_expression": {"kind": "month", "month": "2020-06"},
    }
    result = resolve(req, Mock(return_value=output), today=date(2020, 6, 30))
    assert result.status == "CLARIFY"
    assert result.query_ir is None
    assert result.pending_conditions.time_expression is None


# ---------------------------------------------------------------- 5.2 Pending Convergence (C5.T3)
def test_c5_t3_explicit_metric_reply_converges_instead_of_repeating_clarify():
    """C5.T1->T2->T3: '지급액 또는 사고 건수' -> '2019년.' -> '사고 건수.' converges even if LLM repeats CLARIFY."""
    options = ["기록된 보험금 지급액 합계", "보험 사고 건수"]
    t1 = resolve(
        SemanticRequest(question="지급액 또는 사고 건수 알려줘.", target_id="101"),
        Mock(
            return_value={
                "status": "CLARIFY",
                "clarification": "지급액 합계와 사고 건수 중 어느 항목을 조회할까요?",
                "clarify_options": options,
            }
        ),
    )
    assert t1.status == "CLARIFY"
    pending1 = PendingClarification(
        target_id="101",
        original_question="지급액 또는 사고 건수 알려줘.",
        prompt=ClarificationPrompt(message=t1.clarification, options=t1.clarify_options),
        conditions=t1.pending_conditions or IntentConditions(),
    )

    t2 = resolve(
        SemanticRequest(question="2019년.", target_id="101", pending_clarification=pending1),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "time_expression": {"kind": "year", "year": 2019},
                "clarification": "지급액 합계와 사고 건수 중 어느 항목을 조회할까요?",
                "clarify_options": options,
            }
        ),
    )
    assert t2.status == "CLARIFY"
    assert t2.pending_conditions.time_expression == CalendarYear(kind="year", year=2019)
    assert t2.pending_conditions.metrics == []

    pending2 = pending1.with_reply(
        "2019년.",
        ClarificationPrompt(message=t2.clarification, options=t2.clarify_options),
        t2.pending_conditions,
    )
    # Observed live Claude C5.T3 failure: model repeats CLARIFY with metrics=[]!
    t3 = resolve(
        SemanticRequest(question="사고 건수.", target_id="101", pending_clarification=pending2),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "metrics": [],
                "time_expression": {"kind": "year", "year": 2019},
                "clarification": "지급액 합계와 사고 건수 중 어느 항목을 조회할까요?",
                "clarify_options": options,
            }
        ),
    )
    assert t3.status == "RESOLVED"
    assert t3.query_ir == QueryIR(
        subject="101",
        metrics=["accident_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )


def test_c5_convergence_does_not_bypass_scope_consent_or_composite_options():
    # 1. Must NOT bypass payment scope consent
    scope_pending = PendingClarification(
        target_id="101",
        original_question="2018년에 직접 수령한 보험금은?",
        prompt=ClarificationPrompt(
            message="대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?",
            options=["기록된 보험금 지급액 합계", "보험 사고 건수"],
        ),
        conditions=IntentConditions(
            time_expression=CalendarYear(kind="year", year=2018),
            needs_payment_scope_consent=True,
        ),
    )
    res_scope = resolve(
        SemanticRequest(
            question="지급액", target_id="101", pending_clarification=scope_pending
        ),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "clarification": "대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?",
            }
        ),
    )
    assert res_scope.status == "CLARIFY"
    assert res_scope.query_ir is None
    assert res_scope.pending_conditions.needs_payment_scope_consent is True

    # 2. Must NOT arbitrarily unpack a composite option with extra slot qualifiers
    composite_pending = PendingClarification(
        target_id="101",
        original_question="조회해 줘",
        prompt=ClarificationPrompt(
            message="어느 조건인가요?",
            options=["2018년 피보험자 사고 건수", "2019년 피해자 청구 건수"],
        ),
        conditions=IntentConditions(
            time_expression=CalendarYear(kind="year", year=2019)
        ),
    )
    res_comp = resolve(
        SemanticRequest(
            question="사고 건수", target_id="101", pending_clarification=composite_pending
        ),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "clarification": "어느 조건인가요?",
                "clarify_options": ["2018년 피보험자 사고 건수", "2019년 피해자 청구 건수"],
            }
        ),
    )
    assert res_comp.status == "CLARIFY"
    assert res_comp.query_ir is None


# ---------------------------------------------------------------- 5.3 C1.T2: basis preserved under consent
def test_c1_t2_preserves_explicit_time_dimension_while_waiting_for_scope_consent():
    """C1.T2: model returns CLARIFY with time_dimension='' on '지급월 기준'; basis MUST survive."""
    pending1 = PendingClarification(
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
    t2 = resolve(
        SemanticRequest(
            question="지급월 기준", target_id="101", pending_clarification=pending1
        ),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "clarification": "대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?",
            }
        ),
    )
    assert t2.status == "CLARIFY"
    assert t2.query_ir is None
    assert t2.pending_conditions.needs_payment_scope_consent is True
    assert t2.pending_conditions.metrics == []
    assert t2.pending_conditions.time_dimension == "payment_month"
    assert t2.pending_conditions.origins["time_dimension"] == "explicit"

    pending2 = pending1.with_reply(
        "지급월 기준",
        ClarificationPrompt(message=t2.clarification),
        t2.pending_conditions,
    )
    t3 = resolve(
        SemanticRequest(
            question="대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
            target_id="101",
            pending_clarification=pending2,
        ),
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2018},
            }
        ),
    )
    assert t3.status == "RESOLVED"
    assert t3.query_ir.period.date_type == "payment_month"
    assert t3.query_ir.period.start == "2018-01"


# ---------------------------------------------------------------- 5.3 NEW-02: period expression parsing
@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("2019년 3월부터 5월까지", MonthRange(kind="range", start="2019-03", end="2019-05")),
        ("2019년 1월부터 12월까지", MonthRange(kind="range", start="2019-01", end="2019-12")),
        ("2019년 3월~5월", MonthRange(kind="range", start="2019-03", end="2019-05")),
        ("2019년 1분기", MonthRange(kind="range", start="2019-01", end="2019-03")),
        ("2019년 4분기", MonthRange(kind="range", start="2019-10", end="2019-12")),
        ("2019년 1분기부터 2분기까지", MonthRange(kind="range", start="2019-01", end="2019-06")),
        ("2019년 상반기", MonthRange(kind="range", start="2019-01", end="2019-06")),
        ("2019년 하반기", MonthRange(kind="range", start="2019-07", end="2019-12")),
        ("2019년 말고 2018년", CalendarYear(kind="year", year=2018)),
        ("2018년이 아니라 2019년으로 조회해 주세요", CalendarYear(kind="year", year=2019)),
        ("2018년 대신 2019년 3월부터 5월까지", MonthRange(kind="range", start="2019-03", end="2019-05")),
        # Negative controls: excluded/anchored/full-range expressions MUST stay None!
        ("2018년이 아니라 전체 기간으로 조회해 주세요", None),
        ("2019년은 빼고 조회해 줘", None),
        ("2019년 3월 한 달 전", None),
        ("2019년 3월의 다음 달", None),
        ("전체 기간", None),
        ("2019년 7월 또는 8월", None),
    ],
)
def test_new02_explicit_period_parsing_and_safety(phrase, expected):
    assert explicit_period(phrase) == expected
