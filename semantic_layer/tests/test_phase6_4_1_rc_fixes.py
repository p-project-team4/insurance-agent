"""Phase 6.4.1 RC fixes: natural attribution consent (S4-T3), all_available wire (DEFECT-UI-03), and per-source data_ranges."""

from __future__ import annotations

import json
from datetime import date

import pytest
from insurance_common import Period, QueryIR
from pydantic import ValidationError

from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.claude import _ClaudeIntent, _ClaudePeriod
from semantic_layer.grounding import CatalogGrounding
from semantic_layer.insurance_meaning import (
    SCOPE_PROPOSAL,
    accepts_scope,
    is_scope_request,
)
from semantic_layer.intent import IntentConditions, RelativePeriod
from semantic_layer.models import SemanticRequest
from semantic_layer.service import INSURANCE_CATALOG, load_catalog, resolve

TODAY = date(2026, 12, 9)
GROUNDING = CatalogGrounding(load_catalog(INSURANCE_CATALOG))

# Exact raw Claude outputs recorded in docs/phase6-4-raw-eval-results.json (calls #20, #21, #22)
RAW_S4_T1 = {
    "status": "CLARIFY",
    "metrics": ["paid_amount_sum"],
    "dimensions": [],
    "group_by": [],
    "role": "",
    "time_expression": {
        "kind": "",
        "start": "",
        "end": "",
        "month": "",
        "year": 0,
        "value": 0,
    },
    "time_dimension": "",
    "requires_input": True,
    "clarify_options": ["관련 청구 전체에 기록된 지급액 합계", "기간을 지정하여 조회"],
    "changed_conditions": [],
    "pending_action": "",
    "inherit": [],
    "target_change": False,
    "clarification": (
        "직접 수령한 보험금을 대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요? "
        "그리고 조회 기간을 선택해 주세요."
    ),
    "reason": "",
    "applied_rules": ["payment_attribution_scope"],
}

RAW_S4_T2 = {
    "status": "CLARIFY",
    "metrics": ["paid_amount_sum"],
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
    "time_dimension": "payment_month",
    "requires_input": True,
    "clarify_options": ["관련 청구 전체에 기록된 지급액 합계로 조회"],
    "changed_conditions": [],
    "pending_action": "continue",
    "inherit": [],
    "target_change": False,
    "clarification": (
        "2019년 지급월 기준으로 조회하시려면 지급액에 대해 최종 확인이 필요합니다. "
        "대상자 관련 청구 전체에 기록된 지급액 합계로 조회하시는 것이 맞습니까?"
    ),
    "reason": "",
    "applied_rules": ["payment_attribution_scope", "preserve_explicit_user_intent"],
}

RAW_S4_T3 = {
    "status": "RESOLVED",
    "metrics": ["paid_amount_sum"],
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
    "time_dimension": "payment_month",
    "requires_input": False,
    "clarify_options": [],
    "changed_conditions": [],
    "pending_action": "continue",
    "inherit": [],
    "target_change": False,
    "clarification": "",
    "reason": "",
    "applied_rules": ["payment_attribution_scope"],
}

# Exact raw Claude outputs from Phase 6.4 Browser Turn 3 (call #39) and E2E S9 (call #41)
RAW_BROWSER_T3_CALL39 = {
    "status": "RESOLVED",
    "metrics": ["paid_amount_sum"],
    "dimensions": [],
    "group_by": [],
    "role": "",
    "time_expression": {
        "kind": "all_available",
        "start": "2018-06",
        "end": "",
        "month": "",
        "year": 0,
        "value": 0,
    },
    "time_dimension": "payment_month",
    "requires_input": False,
    "clarify_options": [],
    "changed_conditions": ["metrics", "group_by", "time_dimension"],
    "pending_action": "",
    "inherit": ["role"],
    "target_change": False,
    "clarification": "",
    "reason": "",
    "applied_rules": ["payment_attribution_scope"],
}

RAW_S9_CALL41 = {
    "status": "RESOLVED",
    "metrics": ["accident_count"],
    "dimensions": [],
    "group_by": [],
    "role": "",
    "time_expression": {
        "kind": "all_available",
        "start": "2018-06",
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
    "applied_rules": ["distinguish_accident_claim", "role_population"],
}


def _replay_interpreter(raw_dict: dict):
    raw_json = json.dumps(raw_dict, ensure_ascii=False)

    def _interpret(_prompt: str, request_json: str):
        req = SemanticRequest.model_validate_json(request_json)
        pending = req.pending_clarification
        return _ClaudeIntent.model_validate_json(raw_json, strict=True).to_domain(
            pending.conditions if pending else None,
            previous=req.previous_ir,
            question=req.question,
            grounding=GROUNDING,
            data_start_month=req.data_start_month,
            data_reference_month=req.data_reference_month,
        )

    return _interpret


# ---------------------------------------------------------------- P1: Natural Attribution Consent (S4-T3)
def test_s4_raw_claude_replay_converges_on_natural_prefixed_consent():
    # T1: direct personal receipt -> CLARIFY with consent required
    r1 = resolve(
        SemanticRequest(
            question="직접 수령한 보험금은 얼마야?",
            target_id="9000101",
            data_start_month="2018-07",
            data_reference_month="2020-06",
        ),
        _replay_interpreter(RAW_S4_T1),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r1.status == "CLARIFY"
    assert r1.query_ir is None
    assert r1.pending_conditions is not None
    assert r1.pending_conditions.needs_payment_scope_consent is True

    pending1 = PendingClarification(
        target_id="9000101",
        original_question="직접 수령한 보험금은 얼마야?",
        prompt=ClarificationPrompt(
            message=r1.clarification or "",
            options=r1.clarify_options,
            requires_input=r1.requires_input,
        ),
        conditions=r1.pending_conditions,
    )

    # T2: period + basis only -> still CLARIFY (no consent yet), preserves 2019 & payment_month
    r2 = resolve(
        SemanticRequest(
            question="2019년, 지급월 기준",
            target_id="9000101",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            pending_clarification=pending1,
        ),
        _replay_interpreter(RAW_S4_T2),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r2.status == "CLARIFY"
    assert r2.query_ir is None
    assert r2.pending_conditions is not None
    assert r2.pending_conditions.needs_payment_scope_consent is True
    assert r2.pending_conditions.time_dimension == "payment_month"

    pending2 = pending1.with_reply(
        "2019년, 지급월 기준",
        ClarificationPrompt(
            message=r2.clarification or "",
            options=r2.clarify_options,
            requires_input=r2.requires_input,
        ),
        r2.pending_conditions,
    )

    # T3: exact S4-T3 natural prefixed consent -> RESOLVED with exact QueryIR
    r3 = resolve(
        SemanticRequest(
            question="네, 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
            target_id="9000101",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            pending_clarification=pending2,
        ),
        _replay_interpreter(RAW_S4_T3),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r3.status == "RESOLVED"
    assert r3.query_ir == QueryIR(
        subject="9000101",
        role=None,
        metrics=["paid_amount_sum"],
        period=Period(start="2019-01", end="2019-12", date_type="payment_month"),
        group_by=[],
    )


@pytest.mark.parametrize(
    "reply",
    [
        # 1. Existing explicit consent
        "대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "관련 청구 전체에 기록된 지급액 합계로 조회",
        "그 기준으로 조회해 주세요",
        # 2. Natural affirmative prefix + explicit consent
        "네, 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "예, 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요.",
        "네 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 줘",
        "좋아요, 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "알겠습니다. 대상자 관련 청구 전체에 기록된 지급액 합계로 조회하겠습니다.",
        "네, 알겠습니다. 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "맞아요, 대상자 관련 청구 전체에 기록된 지급액 합계로 집계해 주세요",
        "네, 그 기준으로 조회해 주세요",
        "예, 그 범위로 조회해 주세요",
    ],
)
def test_accepts_scope_allows_explicit_and_prefixed_explicit_consent(reply: str):
    prompt = ClarificationPrompt(message=SCOPE_PROPOSAL)
    assert accepts_scope(prompt, reply) is True


@pytest.mark.parametrize(
    "reply",
    [
        # 3. Bare affirmative words (must NOT unconditionally grant scope consent)
        "네",
        "예",
        "응",
        "좋아요",
        "알겠습니다",
        "맞아요",
        "네, 좋아요",
        "네.",
        # 4. Refusal
        "아니요, 대상자 관련 청구 전체에 기록된 지급액 합계는 원하지 않아요",
        "아니요, 취소할게요",
        "대상자 관련 청구 전체에 기록된 지급액 합계 말고 직접 수령액만 알려줘",
        "그 기준은 아니에요",
        # 5. Conditional / ambiguous
        "네, 만약 직접 수령액과 같다면 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "아마도 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "네, 일단 생각해 볼게요",
        "네, 2019년으로 조회해 주세요",
        "네, 지급월 기준으로요",
        # 6. Different query / other metric
        "네, 2019년 사고 건수 알려줘",
    ],
)
def test_accepts_scope_rejects_bare_refusal_conditional_and_ambiguous(reply: str):
    prompt = ClarificationPrompt(
        message="2019년 지급월 기준으로 조회하시려면 지급액에 대해 최종 확인이 필요합니다.",
        options=["관련 청구 전체에 기록된 지급액 합계로 조회"],
        requires_input=True,
    )
    assert accepts_scope(prompt, reply) is False
    # Bare affirmatives and refusals must also NOT match is_scope_request
    assert is_scope_request(reply) is False


def test_accepts_scope_non_scope_pending_prompt_rejects_short_assent():
    non_scope_prompt = ClarificationPrompt(
        message="어느 기간을 조회할까요?",
        requires_input=True,
    )
    assert accepts_scope(non_scope_prompt, "네, 그 기준으로 조회해 주세요") is False
    assert accepts_scope(non_scope_prompt, "그 기준으로 조회해 주세요") is False
    assert accepts_scope(non_scope_prompt, "네") is False


def test_pending_consent_rejects_bare_affirmative_when_requires_input_and_blocks_resolution():
    pending = PendingClarification(
        target_id="9000101",
        original_question="직접 수령한 보험금은 얼마야?",
        prompt=ClarificationPrompt(
            message=(
                "2019년 지급월 기준으로 조회하시려면 최종 확인이 필요합니다. "
                "대상자 관련 청구 전체에 기록된 지급액 합계로 조회하시는 것이 맞습니까?"
            ),
            options=["관련 청구 전체에 기록된 지급액 합계로 조회"],
            requires_input=True,
        ),
        conditions=IntentConditions(
            time_expression={"kind": "year", "year": 2019},
            time_dimension="payment_month",
            needs_metric_confirmation=True,
            needs_payment_scope_consent=True,
        ),
    )
    # Even if a model optimistically emits RESOLVED on a bare/conditional reply,
    # payment_scope must keep CLARIFY and never emit QueryIR!
    for reply in (
        "네, 조건이 맞으면 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
        "네, 일단 알겠습니다",
        "아니요, 직접 수령액만 필요해요",
    ):
        res = resolve(
            SemanticRequest(
                question=reply,
                target_id="9000101",
                data_start_month="2018-07",
                data_reference_month="2020-06",
                pending_clarification=pending,
            ),
            _replay_interpreter(RAW_S4_T3),
            catalog_dir=INSURANCE_CATALOG,
            today=TODAY,
        )
        assert res.status == "CLARIFY", reply
        assert res.query_ir is None, reply
        assert res.pending_conditions is not None
        assert res.pending_conditions.needs_payment_scope_consent is True


def test_pending_consent_target_change_or_new_query_does_not_treat_as_consent():
    pending = PendingClarification(
        target_id="9000101",
        original_question="직접 수령한 보험금은 얼마야?",
        prompt=ClarificationPrompt(message=SCOPE_PROPOSAL),
        conditions=IntentConditions(
            time_expression={"kind": "year", "year": 2019},
            time_dimension="payment_month",
            needs_metric_confirmation=True,
            needs_payment_scope_consent=True,
        ),
    )
    new_query_raw = {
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
        "time_dimension": "accident_month",
        "requires_input": False,
        "clarify_options": [],
        "changed_conditions": [],
        "pending_action": "new_question",
        "inherit": [],
        "target_change": False,
        "clarification": "",
        "reason": "",
        "applied_rules": ["distinguish_accident_claim"],
    }
    res_new = resolve(
        SemanticRequest(
            question="2019년 사고 건수 알려줘",
            target_id="9000101",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            pending_clarification=pending,
        ),
        _replay_interpreter(new_query_raw),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert res_new.status == "RESOLVED"
    assert res_new.query_ir is not None
    assert res_new.query_ir.metrics == ["accident_count"]

    # Different target_id vs pending.target_id -> BLOCK (fail-closed)
    res_cross = resolve(
        SemanticRequest(
            question="네, 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
            target_id="9000601",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            pending_clarification=pending,
        ),
        _replay_interpreter(RAW_S4_T3),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert res_cross.status == "BLOCK"
    assert res_cross.query_ir is None


# ---------------------------------------------------------------- P1: DEFECT-UI-03 all_available Wire Normalization
def test_defect_ui_03_raw_browser_turn3_and_s9_replay():
    previous_ir = QueryIR(
        subject="9000701",
        role=None,
        metrics=["accident_count"],
        dimensions=[],
        period=Period(start="2018-01", end="2018-12", date_type="accident_month"),
        group_by=["accident_month"],
    )
    # Replay exact Phase 6.4 Browser Turn 3 raw Claude output (call #39)
    r_browser = resolve(
        SemanticRequest(
            question="전체 기간 지급액으로 바꿔 줘",
            target_id="9000701",
            data_start_month="2018-06",
            data_reference_month="2020-06",
            previous_ir=previous_ir,
        ),
        _replay_interpreter(RAW_BROWSER_T3_CALL39),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
        previous_origins={
            "metrics": "explicit",
            "group_by": "explicit",
            "time_expression": "explicit",
        },
    )
    assert r_browser.status == "RESOLVED"
    assert r_browser.query_ir == QueryIR(
        subject="9000701",
        role=None,
        metrics=["paid_amount_sum"],
        period=Period(start="2018-06", end="2020-06", date_type="payment_month"),
        group_by=[],
    )
    assert r_browser.time_basis == "available_range=2018-06..2020-06"

    # Replay exact Phase 6.4 S9 first attempt raw Claude output (call #41)
    r_s9 = resolve(
        SemanticRequest(
            question="전체 기간 사고 건수 알려줘",
            target_id="9000701",
            data_start_month="2018-06",
            data_reference_month="2020-06",
        ),
        _replay_interpreter(RAW_S9_CALL41),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r_s9.status == "RESOLVED"
    assert r_s9.query_ir == QueryIR(
        subject="9000701",
        role=None,
        metrics=["accident_count"],
        period=Period(start="2018-06", end="2020-06", date_type="accident_month"),
        group_by=[],
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2018-07", ""),
        ("", "2020-06"),
        ("2018-07", "2020-06"),
        ("", ""),
    ],
)
def test_all_available_wire_strips_only_matching_authoritative_bounds(
    start: str, end: str
):
    period = _ClaudePeriod(
        kind="all_available", start=start, end=end, month="", year=0, value=0
    )
    canon = period.canonicalized(
        data_start_month="2018-07", data_reference_month="2020-06"
    )
    assert canon.to_domain() == {"kind": "all_available"}
    assert RelativePeriod.model_validate(canon.to_domain()) == RelativePeriod(
        kind="all_available"
    )


@pytest.mark.parametrize(
    ("period_kwargs", "data_start", "data_ref"),
    [
        # Contradicting start month
        ({"start": "2019-01", "end": ""}, "2018-07", "2020-06"),
        # Stale mismatched start month (e.g. 2018-06 vs authoritative DB 2018-07)
        ({"start": "2018-06", "end": ""}, "2018-07", "2020-06"),
        # Contradicting end month
        ({"start": "2018-07", "end": "2019-12"}, "2018-07", "2020-06"),
        # Extra year condition
        ({"start": "2018-07", "end": "2020-06", "year": 2019}, "2018-07", "2020-06"),
        # Extra month condition
        ({"start": "", "end": "", "month": "2019-05"}, "2018-07", "2020-06"),
        # Extra recent_months value condition
        ({"start": "", "end": "", "value": 3}, "2018-07", "2020-06"),
        # Missing authoritative data_start_month -> never guess or strip
        ({"start": "2018-07", "end": ""}, None, "2020-06"),
    ],
)
def test_all_available_wire_rejects_contradicting_or_unverified_fields(
    period_kwargs: dict, data_start: str | None, data_ref: str | None
):
    base = {
        "kind": "all_available",
        "start": "",
        "end": "",
        "month": "",
        "year": 0,
        "value": 0,
    }
    period = _ClaudePeriod(**{**base, **period_kwargs})
    canon = period.canonicalized(
        data_start_month=data_start, data_reference_month=data_ref
    )
    with pytest.raises(ValidationError):
        canon.to_domain()


# ---------------------------------------------------------------- P0: Per-source data_ranges in Semantic Layer
def test_per_source_data_ranges_differ_by_metric_and_time_basis():
    ranges = {
        "accident_count:accident_month": ("2018-07", "2020-06"),
        "paid_amount_sum:payment_month": ("2019-01", "2020-05"),
        "investigated_claim_count:payment_month": None,  # empty table
    }
    raw_paid_all = {
        **RAW_S9_CALL41,
        "metrics": ["paid_amount_sum"],
        "time_expression": {
            "kind": "all_available",
            "start": "",
            "end": "",
            "month": "",
            "year": 0,
            "value": 0,
        },
        "applied_rules": ["payment_attribution_scope"],
    }
    r_paid = resolve(
        SemanticRequest(
            question="전체 기간 지급액 합계 알려줘",
            target_id="9000701",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            data_ranges=ranges,
        ),
        _replay_interpreter(raw_paid_all),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r_paid.status == "RESOLVED"
    assert r_paid.query_ir is not None
    assert r_paid.query_ir.period == Period(
        start="2019-01", end="2020-05", date_type="payment_month"
    )
    assert r_paid.time_basis == "available_range=2019-01..2020-05"

    raw_paid_recent = {
        **raw_paid_all,
        "time_expression": {
            "kind": "recent_months",
            "start": "",
            "end": "",
            "month": "",
            "year": 0,
            "value": 3,
        },
    }
    r_recent = resolve(
        SemanticRequest(
            question="최근 3개월 지급액 합계 알려줘",
            target_id="9000701",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            data_ranges=ranges,
        ),
        _replay_interpreter(raw_paid_recent),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r_recent.status == "RESOLVED"
    assert r_recent.query_ir is not None
    assert r_recent.query_ir.period == Period(
        start="2020-03", end="2020-05", date_type="payment_month"
    )
    assert r_recent.time_basis == "data_reference_month=2020-05"

    # Empty source table -> ABSTAIN (never borrows another table's range)
    raw_inv_all = {
        **RAW_S9_CALL41,
        "metrics": ["investigated_claim_count"],
        "time_expression": {
            "kind": "all_available",
            "start": "",
            "end": "",
            "month": "",
            "year": 0,
            "value": 0,
        },
        "applied_rules": ["distinguish_investigation_fraud"],
    }
    r_empty = resolve(
        SemanticRequest(
            question="전체 기간 지급조사 청구 건수 알려줘",
            target_id="9000701",
            data_start_month="2018-07",
            data_reference_month="2020-06",
            data_ranges=ranges,
        ),
        _replay_interpreter(raw_inv_all),
        catalog_dir=INSURANCE_CATALOG,
        today=TODAY,
    )
    assert r_empty.status == "ABSTAIN"
    assert r_empty.query_ir is None
