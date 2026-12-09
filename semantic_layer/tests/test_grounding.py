from unittest.mock import Mock

import pytest
from insurance_common import QueryIR

from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.grounding import CatalogGrounding
from semantic_layer.intent import CalendarYear, IntentConditions
from semantic_layer.models import SemanticRequest
from semantic_layer.service import INSURANCE_CATALOG, load_catalog, resolve


@pytest.fixture
def catalog():
    return load_catalog(INSURANCE_CATALOG)


@pytest.mark.parametrize(
    ("field", "value", "evidence", "axis", "supported"),
    [
        ("metrics", ["paid_amount_sum"], "지급액", None, True),
        ("metrics", ["paid_amount_sum"], "보험금 지급", None, True),
        ("metrics", ["paid_amount_sum"], "보험금 지급월 기준", None, False),
        ("metrics", ["investigated_claim_count"], "지급조사 청구 건수", None, True),
        ("metrics", ["claim_count"], "지급조사 청구 건수", None, False),
        ("metrics", ["claim_count"], "지급액은 말고 청구 건수", None, True),
        ("metrics", ["paid_amount_sum"], "지급액을 2018년 또는 2019년으로", None, True),
        ("group_by", ["accident_month"], "사고발생월별", None, True),
        ("time_dimension", "accident_month", "사고발생월별", None, False),
        ("time_dimension", "accident_month", "사고 발생 월 기준", None, True),
        ("group_by", ["accident_month"], "사고발생월 기준", None, False),
        ("dimensions", ["accident_month"], "사고발생월 항목 표시", None, True),
        ("time_dimension", "accident_month", "사고발생월 항목 표시", None, False),
        ("group_by", ["payment_month"], "사고월 기준으로 지급월별", None, True),
        ("time_dimension", "accident_month", "사고월 기준으로 지급월별", None, True),
        ("group_by", ["accident_month"], "사고월 기준으로 월별", "accident_month", True),
        ("group_by", ["payment_month"], "월별", "payment_month", True),
        ("time_dimension", "payment_month", "월별", "payment_month", False),
        ("group_by", ["payment_month"], "계약월별", "payment_month", False),
    ],
)
def test_field_grounding(catalog, field, value, evidence, axis, supported):
    assert CatalogGrounding(catalog).supports(field, value, evidence, month_axis=axis) is supported


def test_grounding_uses_only_active_catalog_entries(catalog):
    for definitions in (catalog.metrics, catalog.dimensions):
        assert all(item.synonyms for item in definitions.values() if item.status == "active")

    metric = catalog.metrics["claim_count"]
    metric.synonyms.append("합성 청구 집계")
    assert CatalogGrounding(catalog).supports("metrics", [metric.id], "합성 청구 집계")
    metric.status = "deprecated"
    assert not CatalogGrounding(catalog).supports("metrics", [metric.id], "합성 청구 집계")


def pending_request(
    question,
    *,
    original="집계해 주세요.",
    conditions=None,
    message="조회 조건을 지정해 주세요.",
    options=(),
):
    return SemanticRequest(
        question=question,
        target_id="101",
        pending_clarification=PendingClarification(
            target_id="101",
            original_question=original,
            conditions=conditions if conditions is not None else IntentConditions(),
            prompt=ClarificationPrompt(message=message, options=list(options)),
        ),
    )


@pytest.mark.parametrize("words", ["지급액", "보험금 지급"])
def test_bug04_paid_metric_and_local_period_survive_clarification(words):
    previous = QueryIR(
        subject="101",
        metrics=["claim_count"],
        period={"date_type": "accident_month", "start": "2019-01", "end": "2019-12"},
    )
    original = f"2018년 {words}은?"
    first = resolve(
        SemanticRequest(question=original, target_id="101", previous_ir=previous),
        Mock(return_value={
            "status": "CLARIFY",
            "clarification": "어느 기준으로 볼까요?",
            "clarify_options": ["사고월 기준", "지급월 기준"],
            "metrics": ["paid_amount_sum"],
            "time_expression": {"kind": "inherit"},
        }),
    )
    assert first.status == "CLARIFY"
    assert first.pending_conditions.metrics == ["paid_amount_sum"]
    assert first.pending_conditions.time_expression == CalendarYear(kind="year", year=2018)

    req = pending_request(
        "2번",
        original=original,
        conditions=first.pending_conditions,
        message=first.clarification,
        options=first.clarify_options,
    ).model_copy(update={"previous_ir": previous})
    final = resolve(req, Mock(return_value={"status": "RESOLVED", "time_dimension": "payment_month"}))
    assert final.status == "RESOLVED"
    assert final.query_ir == QueryIR(
        subject="101",
        metrics=["paid_amount_sum"],
        period={"date_type": "payment_month", "start": "2018-01", "end": "2018-12"},
    )


def test_pending_group_edit_preserves_confirmed_time_basis():
    conditions = IntentConditions(
        metrics=["paid_amount_sum"],
        time_dimension="payment_month",
        time_expression=CalendarYear(kind="year", year=2019),
    )
    req = pending_request("사고발생월별로", conditions=conditions)
    result = resolve(req, Mock(return_value={
        "status": "RESOLVED",
        "pending_action": "continue",
        "group_by": ["accident_month"],
        "time_dimension": "accident_month",
        "changed_conditions": ["group_by"],
    }))
    assert result.status == "RESOLVED"
    assert result.query_ir.group_by == ["accident_month"]
    assert result.query_ir.period.date_type == "payment_month"
    assert result.pending_conditions.time_dimension == "payment_month"


def test_monthly_edit_can_ground_group_without_grounding_a_period_basis():
    conditions = IntentConditions(
        metrics=["paid_amount_sum"], time_expression=CalendarYear(kind="year", year=2019)
    )
    req = pending_request("월별로", conditions=conditions)
    result = resolve(req, Mock(return_value={
        "status": "RESOLVED",
        "pending_action": "continue",
        "group_by": ["payment_month"],
        "time_dimension": "accident_month",
    }))
    assert result.status == "RESOLVED"
    assert result.query_ir.group_by == ["payment_month"]
    assert result.query_ir.period.date_type == "payment_month"
    assert result.pending_conditions.time_dimension is None


def test_role_only_removal_cannot_clear_a_grouping():
    conditions = IntentConditions(
        metrics=["paid_amount_sum"],
        group_by=["payment_month"],
        role="insured",
        time_expression=CalendarYear(kind="year", year=2019),
    )
    req = pending_request("역할 구분 없이 보여 주세요", conditions=conditions)
    result = resolve(req, Mock(return_value={
        "status": "RESOLVED", "pending_action": "continue", "changed_conditions": ["group_by"]
    }))
    assert result.status == "CLARIFY"
    assert result.pending_conditions.group_by == ["payment_month"]


def test_pending_can_ground_unlisted_count_paraphrase(catalog):
    words = "사고가 모두 몇 건인지"
    grounding = CatalogGrounding(catalog)
    assert grounding.exact_metric(words) is None
    req = pending_request(
        words, conditions=IntentConditions(time_expression=CalendarYear(kind="year", year=2019))
    )
    result = resolve(req, Mock(return_value={
        "status": "RESOLVED", "pending_action": "continue", "metrics": ["accident_count"]
    }))
    assert result.status == "RESOLVED"
    assert result.query_ir.metrics == ["accident_count"]


def test_resolved_metric_does_not_require_literal_catalog_evidence(catalog):
    words = "2019년 보상으로 나간 돈을 전부 더하면?"
    assert not CatalogGrounding(catalog).supports("metrics", ["paid_amount_sum"], words)
    result = resolve(SemanticRequest(question=words, target_id="101"), Mock(return_value={
        "status": "RESOLVED",
        "metrics": ["paid_amount_sum"],
        "time_expression": {"kind": "year", "year": 2019},
    }))
    assert result.status == "RESOLVED"
    assert result.query_ir.metrics == ["paid_amount_sum"]


@pytest.mark.parametrize("reply", ["2018년", "보험금", "청구 건수", "보험금 지급 건수",
                                     "지급액 또는 청구 건수", "지급액은 빼고"])
def test_pending_does_not_execute_an_unfounded_metric(reply):
    req = pending_request(reply)
    result = resolve(req, Mock(return_value={
        "status": "RESOLVED", "pending_action": "continue", "metrics": ["paid_amount_sum"]
    }))
    assert result.status == "CLARIFY"
    assert result.query_ir is None
    assert result.pending_conditions.metrics == []
    assert result.pending_conditions.needs_metric_confirmation
    if reply == "2018년":
        assert result.pending_conditions.time_expression == CalendarYear(kind="year", year=2018)


@pytest.mark.parametrize("prior_metrics", [[], ["paid_amount_sum"]])
def test_selected_metric_cannot_be_overridden_by_a_conflicting_candidate(prior_metrics):
    req = pending_request(
        "1번",
        original="2018년 지급액은?",
        conditions=IntentConditions(
            metrics=prior_metrics, time_expression=CalendarYear(kind="year", year=2018)
        ),
        options=("청구 건수", "사고 건수"),
    )
    result = resolve(req, Mock(return_value={
        "status": "RESOLVED", "metrics": ["paid_amount_sum"]
    }))
    assert result.status == "CLARIFY"
    assert result.query_ir is None
    assert result.pending_conditions.metrics == []
    assert result.pending_conditions.metric_evidence_start == 2


def test_metric_grounded_in_pending_original_survives_downstream_stop():
    req = pending_request("2018년", original="지급액을 알려 주세요.")
    result = resolve(
        req,
        Mock(return_value={
            "status": "RESOLVED", "pending_action": "continue", "metrics": ["paid_amount_sum"]
        }),
    )
    assert result.status == "RESOLVED"
    assert result.pending_conditions.metrics == ["paid_amount_sum"]
    assert result.pending_conditions.time_expression == CalendarYear(kind="year", year=2018)


def test_monthly_edit_cannot_replace_established_axis_using_a_metric_default():
    conditions = IntentConditions(
        metrics=["paid_amount_sum"],
        group_by=["accident_month"],
        time_expression=CalendarYear(kind="year", year=2019),
    )
    req = pending_request("다시 월별로", conditions=conditions)
    result = resolve(
        req,
        Mock(return_value={
            "status": "RESOLVED",
            "pending_action": "continue",
            "group_by": ["payment_month"],
        }),
    )
    assert result.status == "RESOLVED"
    assert result.query_ir.group_by == ["accident_month"]
    assert result.pending_conditions.group_by == ["accident_month"]
