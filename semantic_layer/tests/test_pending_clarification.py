import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_layer import QueryIR, SemanticRequest, resolve
from semantic_layer.clarification import (
    ClarificationExchange,
    ClarificationPrompt,
    PendingClarification,
)
from semantic_layer.claude import claude_interpreter
from semantic_layer.intent import IntentConditions


def context():
    return PendingClarification(
        target_id="101",
        original_question="대상자 101의 2018년 지급액은?",
        prompt=ClarificationPrompt(
            message="어떤 역할인가요?", options=["101가 피보험자로 나온 경우", "피해자"]
        ),
        exchanges=[
            ClarificationExchange(
                prompt=ClarificationPrompt(message="어느 그룹인가요?"), reply="지급월별"
            )
        ],
        conditions=IntentConditions(group_by=["payment_month"]),
    )


def test_mismatched_pending_subject_does_not_reach_interpreter():
    interpret = Mock()
    req = SemanticRequest(
        question="네", target_id="102", pending_clarification=context()
    )
    assert resolve(req, interpret).status == "BLOCK"
    interpret.assert_not_called()


def test_claude_pending_projection_is_scoped_and_scrubbed():
    pytest.importorskip("anthropic")
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="refusal",
        content=[],
    )
    request = SemanticRequest(
        question="1번", target_id="101", pending_clarification=context()
    )
    result = resolve(
        request, claude_interpreter("fixture", mock_data_only=True, client=client)
    )
    assert result.status == "ABSTAIN"
    kwargs = client.messages.create.call_args.kwargs
    message = kwargs["messages"][0]["content"]
    assert (
        "101" not in message and "target_id" not in message and "subject" not in message
    )
    payload = json.loads(message)
    assert payload["question"] == "선택한 조사 대상이 피보험자로 나온 경우"
    pending = payload["pending_clarification"]
    assert set(pending) == {"original_question", "prompt", "exchanges", "conditions"}
    assert pending["conditions"]["group_by"] == ["payment_month"]
    assert pending["exchanges"][0]["reply"] == "지급월별"
    assert pending["original_question"] not in kwargs["system"]


@pytest.mark.parametrize(
    "field", ["original", "prompt", "option", "old_reply", "condition"]
)
def test_private_value_in_any_pending_field_never_sent(field):
    pytest.importorskip("anthropic")
    pending = context()
    private = "fixture@example.invalid"
    if field == "original":
        pending.original_question = private
    elif field == "prompt":
        pending.prompt.message = private
    elif field == "option":
        pending.prompt.options[0] = private
    elif field == "old_reply":
        pending.exchanges[0].reply = private
    else:
        pending.conditions.metrics = [private]
    request = SemanticRequest(
        target_id="101", question="첫 번째", pending_clarification=pending
    )
    client = Mock()
    interpret = claude_interpreter("fixture", mock_data_only=True, client=client)
    assert resolve(request, interpret).status == "BLOCK"
    client.messages.create.assert_not_called()


@pytest.mark.parametrize("mentioned, expected_calls", [("101", 1), ("102", 0)])
def test_direct_claude_adapter_validates_subject_mentions_inside_pending(
    mentioned, expected_calls
):
    pytest.importorskip("anthropic")
    from semantic_layer.prompt import build_prompt
    from semantic_layer.service import INSURANCE_CATALOG, CatalogPrompt, load_catalog

    pending = context()
    pending.original_question = f"대상자 {mentioned} 지급 내역"
    req = SemanticRequest(target_id="101", question="네", pending_clarification=pending)
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="refusal", content=[]
    )
    prompt = CatalogPrompt(
        build_prompt(load_catalog(INSURANCE_CATALOG)), INSURANCE_CATALOG
    )
    interpret = claude_interpreter("fixture", mock_data_only=True, client=client)
    result = interpret(prompt, req.model_dump_json())
    assert client.messages.create.call_count == expected_calls
    if expected_calls:
        payload = client.messages.create.call_args.kwargs["messages"][0]["content"]
        assert "101" not in payload
    else:
        assert result.status == "BLOCK"


def test_explicit_and_inherited_metric_requires_matching_pending_evidence():
    from pydantic import ValidationError

    from semantic_layer.intent import InterpretedIntent

    fields = {"status": "RESOLVED", "metrics": ["claim_count"], "inherit": ["metrics"]}
    candidate = InterpretedIntent(**fields)
    with pytest.raises(ValidationError, match="inherit_reference_missing"):
        InterpretedIntent.validate_for_request(candidate, reference=None)
    with pytest.raises(ValidationError):
        InterpretedIntent.model_validate(
            fields, context=IntentConditions(metrics=["accident_count"])
        )
    valid = InterpretedIntent.model_validate(
        fields, context=IntentConditions(metrics=["claim_count"])
    )
    assert valid.metrics == ["claim_count"] and not valid.inherit


def test_domain_interpreter_merges_restated_confirmed_role_and_new_period():
    confirmed = IntentConditions(role="insured", metrics=["accident_count"])
    pending = PendingClarification(
        target_id="101",
        original_question="피보험자 사고 건수는?",
        prompt=ClarificationPrompt(message="어느 기간인가요?"),
        conditions=confirmed,
    )
    request = SemanticRequest(
        question="2018년 9월로 하고 피보험자 역할을 유지해 줘",
        target_id="101",
        pending_clarification=pending,
        previous_ir=QueryIR(subject="101", role="victim", metrics=["claim_count"]),
    )
    output = {
        "status": "RESOLVED",
        "pending_action": "continue",
        "role": "insured",
        "inherit": ["role"],
        "changed_conditions": ["role", "time_expression"],
        "time_expression": {"kind": "month", "month": "2018-09"},
    }
    interpreter = Mock(return_value=output)
    result = resolve(request, interpreter)
    assert result.status == "RESOLVED"
    assert result.query_ir == QueryIR(
        subject="101",
        role="insured",
        metrics=["accident_count"],
        period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
    )
    assert json.loads(interpreter.call_args.args[1])["previous_ir"] is None
    assert output["inherit"] == ["role"]
    assert request.pending_clarification.conditions == confirmed


def test_absent_group_reference_distinguishes_harmless_empty_keep_from_indicative_ref():
    """#71: empty optional slot inherit without group reference preserves []; indicative reference clarifies."""
    pending = PendingClarification(
        target_id="101",
        original_question="청구 건수는?",
        prompt=ClarificationPrompt(message="어느 기간인가요?", requires_input=True),
        conditions=IntentConditions(metrics=["claim_count"]),
    )
    # Harmless empty-group inherit (#71): user only answered period, no group reference.
    harmless_req = SemanticRequest(
        target_id="101", question="2018년", pending_clarification=pending
    )
    harmless = resolve(
        harmless_req,
        lambda *_: {
            "status": "RESOLVED",
            "pending_action": "continue",
            "inherit": ["group_by"],
        },
    )
    assert harmless.status == "RESOLVED"
    assert harmless.query_ir.group_by == []
    assert harmless.query_ir.period.start == "2018-01"

    # Indicative absent group reference: user explicitly referred to a non-existent prior group.
    indicative_req = SemanticRequest(
        target_id="101", question="같은 그룹으로 2018년", pending_clarification=pending
    )
    indicative = resolve(
        indicative_req,
        lambda *_: {
            "status": "RESOLVED",
            "pending_action": "continue",
            "inherit": ["group_by"],
        },
    )
    assert indicative.status == "CLARIFY" and indicative.query_ir is None
    assert indicative.pending_conditions.time_expression.year == 2018


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("지난 2019년 7월", {"kind": "month", "month": "2019-07"}),
        ("지난 3년", {"kind": "recent_months", "value": 36}),
        ("최근 6개월", {"kind": "recent_months", "value": 6}),
        ("작년의 청구 건수", {"kind": "last_year"}),
        (
            "2019년 7월부터 2020년 6월까지",
            {"kind": "range", "start": "2019-07", "end": "2020-06"},
        ),
        ("2019년 또는 2020년 청구 건수", None),
        ("2019년 청구 건수 아니면 전체 기간 사고 건수", None),
        ("2019년 7월 또는 8월", None),
        ("작년 또는 최근 6개월", None),
    ],
)
def test_explicit_period_requires_one_grounded_expression(phrase, expected):
    from semantic_layer.clarification import explicit_period

    period = explicit_period(phrase)
    assert (period.model_dump() if period else None) == expected
