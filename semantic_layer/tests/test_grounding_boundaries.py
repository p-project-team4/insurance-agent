"""Insurance meaning boundaries at the non-executable checkpoint and IR boundary."""

import json
from unittest.mock import Mock

import pytest
import yaml
from insurance_common import QueryIR

from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.grounding import CatalogGrounding
from semantic_layer.intent import CalendarYear, IntentConditions
from semantic_layer.models import SemanticRequest
from semantic_layer.prompt import build_prompt
from semantic_layer.service import INSURANCE_CATALOG, load_catalog, resolve

YEAR = CalendarYear(kind="year", year=2018)
PAID = "paid_amount_sum"
INVESTIGATED = "investigated_claim_count"


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(INSURANCE_CATALOG)


def ask(question, **intent):
    return resolve(
        SemanticRequest(question=question, target_id="101"), Mock(return_value=intent)
    )


def checkpoint(original, result):
    return PendingClarification(
        target_id="101",
        original_question=original,
        prompt=prompt(result),
        conditions=result.pending_conditions,
    )


def prompt(result):
    return ClarificationPrompt(
        message=result.clarification,
        options=result.clarify_options,
        requires_input=result.requires_input,
    )


def reply(context, text, **fields):
    intent = {"status": "RESOLVED", "pending_action": "continue", **fields}
    return resolve(
        SemanticRequest(question=text, target_id="101", pending_clarification=context),
        Mock(return_value=intent),
    )


def pending(**slots):
    return PendingClarification(
        target_id="101",
        original_question="집계해 주세요.",
        prompt=ClarificationPrompt(message="조회 조건을 지정해 주세요."),
        conditions=IntentConditions(time_expression=YEAR, **slots),
    )


@pytest.mark.parametrize(
    ("words", "metric", "axis"),
    [
        ("순지급액은?", PAID, None),
        ("미 지급액을", PAID, None),
        ("평균 지급액", PAID, None),
        ("지급액의 평균", PAID, None),
        ("보험금 지급 횟수는?", PAID, None),
        ("보험금 지급 여부 알려줘", PAID, None),
        ("부지급 청구 건수", "claim_count", None),
        ("지급조사 이력이 없는 청구 건수", "claim_count", None),
        ("지급일별로 지급액", PAID, "payment_month"),
        ("사고 발생일별로 사고 건수", "accident_count", "accident_month"),
    ],
)
def test_unsupported_meaning_cannot_produce_an_ir(catalog, words, metric, axis):
    field, value = ("group_by", [axis]) if axis else ("metrics", [metric])
    assert not CatalogGrounding(catalog).supports(field, value, words, month_axis=axis)
    fields = {"metrics": [metric], "group_by": [axis] if axis else []}
    first = ask("2018년 " + words, status="RESOLVED", time_expression=YEAR, **fields)
    follow = reply(pending(metrics=[metric]), words, **fields)
    for result in (first, follow):
        assert result.status == "ABSTAIN"
        assert result.query_ir is None and result.pending_conditions is None


@pytest.mark.parametrize(
    "words",
    ["직접 수령한 보험금", "실제 개인 수령액", "본인 통장에 실제 들어온 보험금"],
)
@pytest.mark.parametrize("status", ["CLARIFY", "RESOLVED"])
def test_scope_requires_its_own_consent_across_a_basis_reply(catalog, words, status):
    original = f"2018년에 {words}은?"
    assert not CatalogGrounding(catalog).supports("metrics", [PAID], original)
    kwargs = (
        {}
        if status == "RESOLVED"
        else {
            "clarification": "어느 기준월을 사용할까요?",
            "clarify_options": ["사고월 기준", "지급월 기준"],
        }
    )
    first = ask(original, status=status, metrics=[PAID], time_expression=YEAR, **kwargs)
    assert first.status == "CLARIFY" and first.query_ir is None
    assert (
        first.pending_conditions.metrics == []
        and first.pending_conditions.needs_payment_scope_consent
    )
    assert first.pending_conditions.time_expression == YEAR
    context = checkpoint(original, first)
    basis = "지급월 기준"
    second = reply(context, basis, metrics=[PAID], time_dimension="payment_month")
    assert second.status == "CLARIFY" and second.query_ir is None
    assert second.pending_conditions.needs_payment_scope_consent
    assert (
        second.pending_conditions.metrics == []
        and second.pending_conditions.time_dimension == "payment_month"
    )
    context = context.with_reply(basis, prompt(second), second.pending_conditions)
    assert reply(context, "아니요").status == "ABSTAIN"
    accepted = reply(context, "네", metrics=[PAID])
    assert accepted.status == "RESOLVED"
    assert accepted.query_ir == QueryIR(
        subject="101",
        metrics=[PAID],
        period={
            "date_type": "payment_month",
            "start": "2018-01",
            "end": "2018-12",
        },
    )
    assert not accepted.pending_conditions.needs_payment_scope_consent

    # A downstream Judge can invalidate the basis after consent.
    context = context.with_reply(
        "네",
        ClarificationPrompt(message="어느 기준월인가요?"),
        accepted.pending_conditions.model_copy(update={"time_dimension": None}),
    )
    final = reply(context, "사고월 기준", time_dimension="accident_month")
    assert (
        final.query_ir.metrics == [PAID]
        and final.query_ir.period.date_type == "accident_month"
    )


def test_legacy_checkpoint_with_premature_metric_requires_scope_consent():
    context = pending(metrics=[PAID])
    context.original_question = "2018년 본인이 직접 수령한 보험금은?"
    result = reply(
        context, "지급월 기준", metrics=[PAID], pending_action="new_question"
    )
    assert (
        result.status == "CLARIFY"
        and result.query_ir is None
        and not result.starts_new_question
    )
    assert (
        result.pending_conditions.metrics == []
        and result.pending_conditions.needs_payment_scope_consent
    )


@pytest.mark.parametrize(
    "words,expected",
    [
        ("관련 청구에 기록된 지급액 합계 기준으로 조회해 주세요", "RESOLVED"),
        ("관련 청구에 기록된 지급액 합계 말고요", "CLARIFY"),
        ("지급액", "CLARIFY"),
        ("기간은 2019년으로", "CLARIFY"),
    ],
)
def test_only_scoped_acceptance_can_release_receipt_request(words, expected):
    original = "2018년 직접 받은 금액은?"
    first = ask(original, status="RESOLVED", metrics=[PAID], time_expression=YEAR)
    result = reply(checkpoint(original, first), words, metrics=[PAID])
    assert result.status == expected
    if expected == "RESOLVED":
        assert result.query_ir.metrics == [PAID]
    else:
        assert result.query_ir is None
        assert (
            result.pending_conditions.metrics == []
            and result.pending_conditions.needs_payment_scope_consent
        )


@pytest.mark.parametrize(
    "metric,expected", [(INVESTIGATED, "RESOLVED"), ("claim_count", "CLARIFY")]
)
def test_investigated_claim_qualifier(catalog, metric, expected):
    words = "2018년 지급 조사된 청구가 몇 건이야?"
    assert CatalogGrounding(catalog).supports("metrics", [metric], words) == (
        metric == INVESTIGATED
    )
    for result in (
        ask(words, status="RESOLVED", metrics=[metric], time_expression=YEAR),
        reply(pending(), words, metrics=[metric]),
    ):
        assert result.status == expected
        if metric == INVESTIGATED:
            assert result.query_ir.metrics == [INVESTIGATED]
        else:
            assert result.query_ir is None and result.pending_conditions.metrics == []


@pytest.mark.parametrize(
    "field,value,words,positive",
    [
        ("role", "insured", "역할 구분 없이 보여 주세요", True),
        ("role", "insured", "피보험자 조건 없이 보여 주세요", True),
        ("role", "insured", "피해자 조건 없이 보여 주세요", False),
        ("role", "insured", "월별 집계 없이", False),
        ("group_by", ["payment_month"], "월별 집계 없이 전체 합계", True),
        ("group_by", ["payment_month"], "역할 구분 없이", False),
        ("time_dimension", "accident_month", "사고월 기준은 빼고", True),
        ("time_dimension", "payment_month", "지급월 기준은 빼고", True),
        ("time_dimension", "payment_month", "사고월 기준은 빼고", False),
        ("time_dimension", "payment_month", "지급월 기준은 빼지 말고", False),
    ],
)
def test_removal_only_changes_the_named_filter(catalog, field, value, words, positive):
    assert CatalogGrounding(catalog).supports_removal(field, words, value) == positive
    slots = {
        "metrics": [PAID],
        "role": "insured",
        "group_by": ["payment_month"],
        "time_dimension": "accident_month",
    }
    slots[field] = value
    context = pending(**slots)
    result = reply(context, words, changed_conditions=[field])
    if positive:
        assert result.status == "RESOLVED" and result.query_ir.subject == "101"
        assert (
            result.query_ir.metrics == [PAID]
            and result.query_ir.period.start == "2018-01"
        )
        assert result.query_ir.role == (None if field == "role" else slots["role"])
        assert result.query_ir.group_by == (
            [] if field == "group_by" else slots["group_by"]
        )
        assert result.query_ir.period.date_type == (
            "payment_month" if field == "time_dimension" else slots["time_dimension"]
        )
        assert getattr(result.pending_conditions, field) == getattr(
            IntentConditions(), field
        )
    else:
        assert result.status == "CLARIFY" and result.query_ir is None
        assert getattr(result.pending_conditions, field) == value


def test_basis_and_changed_metric_establish_independent_month_axes(catalog):
    words = "보험금 지급 기준일로"
    grounding = CatalogGrounding(catalog)
    assert grounding.supports("time_dimension", "payment_month", words)
    assert not grounding.has_reference("metrics", words)
    basis = reply(
        pending(metrics=[INVESTIGATED]), words, time_dimension="payment_month"
    )
    assert (
        basis.query_ir.metrics == [INVESTIGATED]
        and basis.query_ir.period.date_type == "payment_month"
    )
    changed = reply(
        pending(metrics=[PAID], group_by=["payment_month"]),
        "사고 건수로 바꾸고 월별로",
        metrics=["accident_count"],
        group_by=["accident_month"],
        changed_conditions=["metrics", "group_by"],
    )
    assert changed.query_ir.metrics == [
        "accident_count"
    ] and changed.query_ir.group_by == ["accident_month"]
    assert changed.query_ir.period.date_type == "accident_month"


@pytest.mark.parametrize(
    "field,value,words,supported",
    [
        (
            "group_by",
            ["accident_month", "payment_month"],
            "사고월별 또는 지급월별",
            False,
        ),
        ("group_by", ["accident_month"], "사고월별 또는 지급월별", False),
        (
            "time_dimension",
            "payment_month",
            "사고월 기준이 아니고 지급월 기준으로",
            True,
        ),
        (
            "time_dimension",
            "accident_month",
            "사고월 기준이 아니고 지급월 기준으로",
            False,
        ),
        ("role", "victim", "피보험자 역할 말고 피해자 역할", True),
        ("role", "insured", "피보험자 역할 말고 피해자 역할", False),
    ],
)
def test_alternatives_and_exclusions_at_the_slot_boundary(
    catalog, field, value, words, supported
):
    assert CatalogGrounding(catalog).supports(field, value, words) == supported
    result = ask(
        "2018년 " + words,
        status="RESOLVED",
        metrics=[PAID],
        time_expression=YEAR,
        **{field: value},
    )
    if supported:
        assert result.query_ir is not None
        assert getattr(result.pending_conditions, field) == value
    else:
        assert result.status == "CLARIFY" and result.query_ir is None


def test_clarify_conflict_cannot_resurrect_earlier_metric():
    context = pending(metrics=[PAID])
    context.original_question = "2018년 지급액"
    first = reply(
        context,
        "청구 건수",
        metrics=[PAID],
        status="CLARIFY",
        clarification="어느 지표인가요?",
    )
    assert first.status == "CLARIFY" and first.query_ir is None
    assert (
        first.pending_conditions.metric_evidence_start == 2
        and first.pending_conditions.metrics == []
    )
    context = context.with_reply("청구 건수", prompt(first), first.pending_conditions)
    second = reply(context, "2019년", metrics=["claim_count"])
    assert second.status == "CLARIFY" and second.query_ir is None
    assert second.pending_conditions.time_expression.year == 2019
    context = context.with_reply("2019년", prompt(second), second.pending_conditions)
    assert reply(context, "사고 건수", metrics=["accident_count"]).query_ir.metrics == [
        "accident_count"
    ]


def test_undisputed_paraphrase_can_resume_after_basis_review():
    words = "2018년 보상으로 나간 돈을 전부 더하면?"
    first = ask(words, status="RESOLVED", metrics=[PAID], time_expression=YEAR)
    assert first.pending_conditions.metrics == [PAID]
    assert first.pending_conditions.time_dimension is None
    context = PendingClarification(
        target_id="101",
        original_question=words,
        prompt=ClarificationPrompt(message="어느 기준월인가요?"),
        conditions=first.pending_conditions,
    )
    assert (
        reply(context, "지급월 기준", time_dimension="payment_month").query_ir
        == first.query_ir
    )


def test_prompt_and_catalog_describe_the_same_scope(catalog):
    system = build_prompt(catalog)
    rendered = yaml.safe_load(system.split("<CATALOG>\n")[1].split("</CATALOG>")[0])
    definition = rendered["metrics"][PAID]
    assert "payment_attribution_scope" in definition["rule_refs"]
    assert set(definition["synonyms"]).isdisjoint(
        {"수령액", "수령한 보험금", "수령한 금액", "받은 금액"}
    )
    assert "지급일" not in rendered["dimensions"]["payment_month"]["synonyms"]
    assert "사고 발생일" not in rendered["dimensions"]["accident_month"]["synonyms"]
    rule = rendered["rules"]["payment_attribution_scope"]["params"]["instruction"]
    assert "직접 수령액" in rule and "동의" in rule
    assert "기간이나 기준월 선택은 귀속 동의가 아니다" in system
    examples = [
        json.loads(line) for line in system.split("Few-shot Examples\n")[1].splitlines()
    ]
    receipt = next(e["output"] for e in examples if "통장" in e["question"])
    assert receipt["status"] == "CLARIFY" and not receipt.get("metrics")
    assert "청구 전체에 기록된 지급액 합계" in receipt["clarification"]


@pytest.mark.parametrize(
    "words",
    [
        "이미 지급액을 합산해 줘",
        "평균 지급액 말고 지급액 합계",
        "지급일별 말고 월별로 지급액",
    ],
)
def test_supported_sum_is_not_vetoed_by_unrelated_or_excluded_words(words, catalog):
    assert CatalogGrounding(catalog).supports("metrics", [PAID], words)
    result = ask(
        "2018년 " + words, status="RESOLVED", metrics=[PAID], time_expression=YEAR
    )
    assert result.query_ir.metrics == [PAID]


def test_payment_event_count_cannot_be_substituted_with_sum():
    result = ask(
        "2018년 보험금 지급 건수",
        status="RESOLVED",
        metrics=[PAID],
        time_expression=YEAR,
    )
    assert result.status == "CLARIFY" and result.query_ir is None
    assert result.pending_conditions.metrics == []


def test_disputed_role_cannot_disappear_into_an_unfiltered_query():
    result = reply(
        pending(metrics=[PAID]), "피보험자 역할 말고 피해자 역할", role="insured"
    )
    assert result.status == "CLARIFY" and result.query_ir is None


def test_scoped_choice_can_supply_the_consented_metric_without_a_model_repeat():
    original = "2018년 개인 수령액은?"
    first = ask(original, status="RESOLVED", metrics=[PAID], time_expression=YEAR)
    accepted = reply(checkpoint(original, first), "네")
    assert accepted.query_ir.metrics == [PAID]
    assert accepted.query_ir.period.start == "2018-01"


def test_wrong_candidate_after_scoped_consent_does_not_execute():
    original = "2018년 개인 수령액은?"
    first = ask(original, status="RESOLVED", metrics=[PAID], time_expression=YEAR)
    rejected = reply(checkpoint(original, first), "네", metrics=["claim_count"])
    assert rejected.status == "CLARIFY" and rejected.query_ir is None
    assert rejected.pending_conditions.metrics == []
    assert not rejected.pending_conditions.needs_payment_scope_consent


def test_free_basis_reply_cannot_reset_a_scope_question():
    original = "2018년 개인 수령액은?"
    first = ask(original, status="RESOLVED", metrics=[PAID], time_expression=YEAR)
    result = reply(
        checkpoint(original, first),
        "보험금 지급 기준일로 해 주세요",
        metrics=[PAID],
        time_dimension="payment_month",
        pending_action="new_question",
    )
    assert result.status == "CLARIFY" and result.query_ir is None
    assert not result.starts_new_question and result.pending_conditions.metrics == []


def test_interpreter_can_flag_an_unlisted_receipt_paraphrase():
    original = "2018년에 내 손에 들어온 돈은?"
    scope = "관련 청구에 기록된 지급액 합계로 조회할까요?"
    first = ask(
        original,
        status="CLARIFY",
        clarification=scope,
        applied_rules=["payment_attribution_scope"],
    )
    assert first.pending_conditions.needs_payment_scope_consent
    again = reply(checkpoint(original, first), "지급월 기준", metrics=[PAID])
    assert again.status == "CLARIFY" and again.query_ir is None
