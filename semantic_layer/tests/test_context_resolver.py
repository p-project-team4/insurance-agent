"""Phase 6.2B tests: unified ContextResolver, SlotOp/SlotOrigin transitions, and invalidation."""

from unittest.mock import Mock

import pytest
from insurance_common import QueryIR

from semantic_layer import SemanticRequest, resolve
from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.context import (
    ContextBase,
    SlotUpdate,
    TurnPatch,
    merge_context,
)
from semantic_layer.intent import CalendarYear, IntentConditions, MonthRange


# ---------------------------------------------------------------- SlotOp / SlotOrigin state transitions
def test_slot_op_transitions_distinguish_unspecified_cleared_and_ambiguous():
    base = ContextBase.from_pending(
        PendingClarification(
            target_id="101",
            original_question="2019년 피보험자 지급액을 월별로",
            prompt=ClarificationPrompt(message="확인"),
            conditions=IntentConditions(
                metrics=["paid_amount_sum"],
                role="insured",
                group_by=["payment_month"],
                time_expression=CalendarYear(kind="year", year=2019),
                origins={
                    "metrics": "explicit",
                    "role": "explicit",
                    "group_by": "explicit",
                    "time_expression": "explicit",
                },
            ),
        )
    )
    patch = TurnPatch(
        updates={
            "metrics": SlotUpdate(op="unspecified", ambiguous=True),
            "role": SlotUpdate(op="keep"),
            "group_by": SlotUpdate(op="clear", origin="cleared"),
            "dimensions": SlotUpdate(op="unspecified"),
            "time_expression": SlotUpdate(
                op="set",
                value=CalendarYear(kind="year", year=2018),
                origin="explicit",
            ),
            "time_dimension": SlotUpdate(
                op="set", value="payment_month", origin="default"
            ),
        }
    )
    resolved = merge_context(base, patch)

    assert resolved.slots.metrics == []
    assert "metrics" in resolved.ambiguous
    assert resolved.needs_metric_confirmation is True
    assert resolved.slots.role == "insured"
    assert resolved.origins["role"] == "explicit"
    assert resolved.slots.group_by == []
    assert resolved.origins["group_by"] == "cleared"
    assert "dimensions" not in resolved.origins  # unspecified != cleared
    assert resolved.slots.time_expression == CalendarYear(kind="year", year=2018)
    assert resolved.origins["time_expression"] == "explicit"
    assert resolved.origins["time_dimension"] == "default"

    snapshot = resolved.to_pending_conditions(always_return=True)
    assert snapshot.metrics == []
    assert "metrics" in snapshot.disputed_fields
    assert snapshot.role == "insured"
    assert snapshot.group_by == []
    assert snapshot.origins["group_by"] == "cleared"
    assert "dimensions" not in snapshot.origins
    assert snapshot.time_expression == CalendarYear(kind="year", year=2018)
    # CRITICAL INVARIANT: default origin MUST NEVER be promoted into checkpoint!
    assert snapshot.time_dimension is None
    assert "time_dimension" not in snapshot.origins


def test_previous_ir_base_does_not_fabricate_explicit_origins():
    prev = QueryIR(
        subject="101",
        role="insured",
        metrics=["paid_amount_sum"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
    )
    base = ContextBase.from_previous_ir(prev)
    assert base.origins == {}
    patch = TurnPatch(
        updates={
            "metrics": SlotUpdate(op="keep"),
            "role": SlotUpdate(op="keep"),
            "time_expression": SlotUpdate(op="keep"),
            "time_dimension": SlotUpdate(op="keep", origin="default"),
        }
    )
    resolved = merge_context(base, patch)
    assert resolved.origins["metrics"] == "inherited"
    assert resolved.origins["role"] == "inherited"
    assert resolved.origins["time_expression"] == "inherited"
    assert resolved.origins["time_dimension"] == "default"
    snapshot = resolved.to_pending_conditions(always_return=True)
    assert snapshot.origins["role"] == "inherited"
    assert snapshot.time_dimension is None


def test_legacy_checkpoint_without_origins_still_preserves_confirmed_values():
    legacy = IntentConditions.model_validate(
        {
            "metrics": ["claim_count"],
            "role": "victim",
            "time_expression": {"kind": "year", "year": 2019},
        }
    )
    assert legacy.origins == {}
    assert legacy.disputed_fields == []
    pending = PendingClarification(
        target_id="101",
        original_question="2019년 피해자 청구 건수",
        prompt=ClarificationPrompt(message="확인"),
        conditions=legacy,
    )
    base = ContextBase.from_pending(pending)
    assert base.origins["metrics"] == "explicit"
    assert base.origins["role"] == "explicit"
    assert "group_by" not in base.origins


# ---------------------------------------------------------------- Phase 6.1.2 8-case default time_dimension regression
@pytest.mark.parametrize(
    ("case_id", "question", "previous_ir", "output"),
    [
        (
            "A1",
            "2019년 사고 건수를 알려줘.",
            None,
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "accident_month",
            },
        ),
        (
            "A2",
            "2019년 보상으로 나간 돈을 전부 더하면?",
            None,
            {
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "payment_month",
            },
        ),
        (
            "A3",
            "사고가 모두 몇 건인지 알려줘.",
            None,
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_dimension": "accident_month",
            },
        ),
        (
            "A4",
            "2019년 지급액을 월별로 보여줘.",
            None,
            {
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "group_by": ["payment_month"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "payment_month",
            },
        ),
        (
            "C3",
            "2018년으로 바꿔 줘",
            QueryIR(
                subject="101",
                metrics=["paid_amount_sum"],
                period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
            ),
            {
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2018},
                "time_dimension": "payment_month",
                "inherit": ["metrics", "dimensions", "group_by", "role"],
                "changed_conditions": ["time_expression"],
            },
        ),
        (
            "C4",
            "사고 건수로 바꾸고 월별로 보여줘",
            QueryIR(
                subject="101",
                metrics=["paid_amount_sum"],
                group_by=["payment_month"],
                period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
            ),
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "dimensions": ["accident_month"],
                "group_by": ["accident_month"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "accident_month",
                "changed_conditions": ["metrics", "group_by", "dimensions"],
            },
        ),
        (
            "D3",
            "2019년 피보험자 지급액 합계는?",
            QueryIR(
                subject="101",
                role="insured",
                metrics=["claim_count"],
                period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
            ),
            {
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "role": "insured",
                "inherit": ["role"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "payment_month",
            },
        ),
    ],
)
def test_default_time_dimension_is_never_promoted_to_pending_conditions(
    case_id, question, previous_ir, output
):
    """Phase 6.1.2 regression: default time_dimension from LLM must not pollute checkpoint."""
    req = SemanticRequest(question=question, target_id="101", previous_ir=previous_ir)
    result = resolve(req, Mock(return_value=output))
    assert result.pending_conditions is not None
    assert result.pending_conditions.time_dimension is None, (
        f"{case_id}: default time_dimension leaked into pending_conditions"
    )
    assert "time_dimension" not in result.pending_conditions.origins
    if case_id == "D3":
        # #75: inherited role MUST still be preserved in downstream snapshot!
        assert result.pending_conditions.role == "insured"
        assert result.pending_conditions.origins["role"] == "inherited"
    if case_id == "C4":
        # C4: copied previous year MUST be preserved as inherited period in snapshot!
        assert result.pending_conditions.time_expression == MonthRange(
            kind="range", start="2019-01", end="2019-12"
        )
        assert result.pending_conditions.origins["time_expression"] == "inherited"


def test_explicit_time_dimension_is_preserved_in_pending_conditions():
    req = SemanticRequest(
        question="2019년 지급월 기준으로 지급액 합계를 알려줘.", target_id="101"
    )
    result = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "payment_month",
            }
        ),
    )
    assert result.status == "RESOLVED"
    assert result.pending_conditions.time_dimension == "payment_month"
    assert result.pending_conditions.origins["time_dimension"] == "explicit"


# ---------------------------------------------------------------- Downstream invalidation
def test_pending_invalidation_only_clears_disputed_slots_and_preserves_scope_consent():
    pending = PendingClarification(
        target_id="101",
        original_question="2018년 직접 수령한 보험금은?",
        prompt=ClarificationPrompt(message="어느 기준월인가요?"),
        conditions=IntentConditions(
            metrics=["paid_amount_sum"],
            role="insured",
            group_by=["payment_month"],
            time_expression=CalendarYear(kind="year", year=2018),
            time_dimension="payment_month",
            origins={
                "metrics": "explicit",
                "role": "explicit",
                "group_by": "explicit",
                "time_expression": "explicit",
                "time_dimension": "explicit",
            },
            needs_payment_scope_consent=True,
        ),
    )
    # TIME_BASIS_CONFUSION clears ONLY time_dimension, preserving role, metrics, period, and consent!
    after_basis = pending.invalidate(["TIME_BASIS_CONFUSION"])
    c = after_basis.conditions
    assert c.time_dimension is None
    assert "time_dimension" not in c.origins
    assert "time_dimension" in c.disputed_fields
    assert c.metrics == ["paid_amount_sum"]
    assert c.role == "insured"
    assert c.group_by == ["payment_month"]
    assert c.time_expression == CalendarYear(kind="year", year=2018)
    assert c.needs_payment_scope_consent is True

    # METRIC_CONFUSION clears metrics and sets needs_metric_confirmation + metric_evidence_start
    after_metric = pending.invalidate(["METRIC_CONFUSION"])
    cm = after_metric.conditions
    assert cm.metrics == []
    assert "metrics" not in cm.origins
    assert "metrics" in cm.disputed_fields
    assert cm.needs_metric_confirmation is True
    assert cm.metric_evidence_start == 2
    assert cm.role == "insured"
    assert cm.time_expression == CalendarYear(kind="year", year=2018)
    assert cm.needs_payment_scope_consent is True


# ---------------------------------------------------------------- NEW-04: same period inheritance
def test_new04_same_period_inheritance_preserves_period_in_snapshot():
    previous = QueryIR(
        subject="101",
        metrics=["paid_amount_sum"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
    )
    req = SemanticRequest(
        question="같은 기간의 사고 건수는?", target_id="101", previous_ir=previous
    )
    result = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "inherit"},
            }
        ),
    )
    assert result.status == "RESOLVED"
    assert result.query_ir.period.start == "2019-01"
    assert result.query_ir.period.end == "2019-12"
    assert result.query_ir.period.date_type == "accident_month"
    assert result.pending_conditions.time_expression == MonthRange(
        kind="range", start="2019-01", end="2019-12"
    )
    assert result.pending_conditions.origins["time_expression"] == "inherited"
    assert result.pending_conditions.time_dimension is None
