"""시맨틱 레이어 어댑터 테스트. Claude 대신 가짜 interpreter를 넣는다."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from semantic_layer import SemanticResult
from semantic_layer.intent import InterpretedIntent

from query_service import wiring
from query_service.adapters.semantic import SemanticLayerInterpreter, to_interpretation
from query_service.contracts import InternalStatus, QueryRequest
from query_service.mocks import MockInterpreter, mock_components
from query_service.ports import QueryIR
from query_service.service import QueryService


class FakeInterpreter:
    """요청 문맥을 기록하고 지정된 의미 해석을 반환한다."""

    def __init__(self, result: dict | None = None) -> None:
        self.result = result
        self.requests: list[dict] = []

    def __call__(self, prompt: str, request_json: str) -> InterpretedIntent:
        request = json.loads(request_json)
        self.requests.append(request)
        if self.result is not None:
            return InterpretedIntent.model_validate(self.result)
        return InterpretedIntent(
            status="RESOLVED",
            metrics=["claim_count"],
            time_expression={"kind": "year", "year": 2019},
            applied_rules=["distinguish_accident_claim"],
        )


def interp(fake: FakeInterpreter, **kwargs) -> SemanticLayerInterpreter:
    return SemanticLayerInterpreter(fake, **kwargs)


def test_resolved_becomes_query_ir() -> None:
    fake = FakeInterpreter()
    result = interp(fake).interpret("2019년 청구 몇 건이야", "101", [], None, [])
    assert result.status is InternalStatus.RESOLVED
    assert result.query_ir == QueryIR(
        subject="101",
        metrics=["claim_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )
    assert "distinguish_accident_claim" in result.applied_rules
    assert result.semantic.time_basis
    assert fake.requests[0] == {
        "question": "2019년 청구 몇 건이야",
        "pending_clarification": None,
        "target_id": "101",
        "data_reference_month": "2020-06",  # config.DATA_END
        "data_start_month": "2018-06",  # config.DATA_START
        "previous_ir": None,
        "attempted_ir": None,
        "feedback": [],
    }


def test_previous_ir_is_sent_to_semantic_layer() -> None:
    fake = FakeInterpreter()
    prev = QueryIR(subject="101", metrics=["demo_count"])
    failed = QueryIR(subject="101", metrics=["unknown"])
    feedback = ["등록된 지표 ID를 확인하세요."]
    interp(fake).interpret("그럼 월별로는?", "101", [], prev, feedback, attempted_ir=failed)
    assert fake.requests[0]["attempted_ir"] == failed.model_dump(mode="json")
    assert fake.requests[0]["feedback"] == feedback
    assert fake.requests[0]["previous_ir"]["metrics"] == ["demo_count"]


@pytest.mark.parametrize(
    ("result", "status", "code", "message"),
    [
        ({"status": "CLARIFY", "clarification": "어느 기간?"}, "CLARIFY", "CLARIFY_SEMANTIC",
         "어느 기간?"),
        ({"status": "BLOCK", "reason": "범위 밖"}, "BLOCK", "BLOCK_SEMANTIC", "범위 밖"),
        ({"status": "ABSTAIN", "reason": "근거 부족"}, "ABSTAIN", "ABSTAIN_SEMANTIC", "근거 부족"),
    ],
)  # fmt: skip
def test_stop_statuses_pass_through(result: dict, status: str, code: str, message: str) -> None:
    out = interp(FakeInterpreter(result)).interpret("질문", "101", [], None, [])
    assert out.status == status
    assert out.reason_code == code
    assert out.message == message
    assert out.query_ir is None


@pytest.mark.parametrize("field", ["previous_ir", "attempted_ir"])
def test_other_subject_is_blocked_before_llm(field: str) -> None:
    fake = FakeInterpreter()
    args = dict(previous_ir=None, attempted_ir=None, feedback=[])
    args[field] = QueryIR(subject="102", metrics=["claim_count"])
    assert interp(fake).interpret("청구 몇 건?", "101", [], **args).status == "BLOCK"
    assert fake.requests == []


def test_model_target_change_blocks() -> None:
    fake = FakeInterpreter({"status": "BLOCK", "target_change": True, "reason": "대상 변경"})
    assert interp(fake).interpret("다른 사람도", "101", [], None, []).status == "BLOCK"


def test_missing_target_asks_back_without_calling_llm() -> None:
    fake = FakeInterpreter()
    out = interp(fake).interpret("청구 몇 건이야", None, [], None, [])
    assert out.status == "CLARIFY" and out.reason_code == "CLARIFY_NO_TARGET"
    assert fake.requests == []


def test_to_interpretation_keeps_rules_on_stop() -> None:
    r = SemanticResult(status="ABSTAIN", reason="x", applied_rules=["demo_scope"])
    assert to_interpretation(r).applied_rules == ["demo_scope"]


def test_graph_with_semantic_adapter_carries_previous_ir() -> None:
    fake = FakeInterpreter()
    components = mock_components()
    components.interpreter = interp(fake)
    service = QueryService(components)
    first = service.ask(
        QueryRequest(session_id="sem", question="2019년 청구 몇 건이야", target="101")
    )
    service.ask(QueryRequest(session_id="sem", question="그럼 월별로는?", target="101"))
    assert first.status == "ANSWER"
    assert first.evidence.query_ir == {
        "subject": "101", "role": None, "metrics": ["claim_count"],
        "dimensions": [], "group_by": [],
        "period": {"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    }  # fmt: skip
    assert "distinguish_accident_claim" in first.evidence.semantic.semantic_rules
    assert first.evidence.semantic.time_basis
    assert fake.requests[0]["previous_ir"] is None
    assert fake.requests[1]["previous_ir"]["subject"] == "101"


# ---------------------------------------------------------------- 환경변수 전환
def test_default_components_is_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wiring.INTERPRETER_ENV, raising=False)
    assert isinstance(wiring.default_components().interpreter, MockInterpreter)


def test_claude_switch_needs_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.INTERPRETER_ENV, "claude")
    for name in wiring.MODEL_ENVS:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError):
        wiring.default_components()


def test_claude_switch_uses_semantic_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    import semantic_layer.claude

    calls: list[str] = []

    def fake_claude_interpreter(model: str, *, mock_data_only: bool):
        assert mock_data_only
        calls.append(model)
        return FakeInterpreter()

    monkeypatch.setattr(semantic_layer.claude, "claude_interpreter", fake_claude_interpreter)
    monkeypatch.setenv(wiring.INTERPRETER_ENV, "claude")
    monkeypatch.setenv("QUERY_SERVICE_CLAUDE_MODEL", "test-model")
    monkeypatch.setenv("QUERY_SERVICE_MOCK_DATA_ONLY", "true")
    components = wiring.default_components()
    assert isinstance(components.interpreter, SemanticLayerInterpreter)
    assert calls == ["test-model"]


def test_unknown_interpreter_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.INTERPRETER_ENV, "gpt")
    with pytest.raises(ValueError):
        wiring.default_components()


def wire_response(fields):
    from types import SimpleNamespace

    period = {"kind": "", "start": "", "end": "", "month": "", "year": 0, "value": 0}
    period.update(fields.get("time_expression", {}))
    output = {
        "status": "RESOLVED",
        "metrics": [],
        "dimensions": [],
        "group_by": [],
        "role": "",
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
        **fields,
        "time_expression": period,
    }
    return SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(output))]
    )


def _issue64_fixture(name):
    return json.loads((Path(__file__).parent / "fixtures" / name).read_text())


def _claude_query_service(client, *, judge=None):
    from semantic_layer.claude import claude_interpreter

    components = mock_components()
    components.interpreter = SemanticLayerInterpreter(
        claude_interpreter("fixture", mock_data_only=True, client=client)
    )
    components.judge = judge
    engine = Mock(wraps=components.engine)
    components.engine = engine
    return QueryService(components), engine


def _offline_claude_service(*responses, judge=None):
    pytest.importorskip("anthropic")
    client = Mock()
    client.messages.create.side_effect = [wire_response(response) for response in responses]
    service, engine = _claude_query_service(client, judge=judge)
    return service, client, engine


def _issue64_ask(service, question, *, session="issue64", target="101"):
    return service.ask(QueryRequest(session_id=session, question=question, target=target))


def _issue64_state(service, session="issue64"):
    return service.graph.get_state({"configurable": {"thread_id": session}}).values


def test_issue64_follow_up_fixture_uses_last_successful_date_type():
    follow_up = _issue64_fixture("issue64_follow_up.json")
    service, client, engine = _offline_claude_service(
        {"metrics": ["claim_count"], "time_expression": {"kind": "year", "year": 2019}},
        follow_up,
        follow_up,
        follow_up,
    )
    first = _issue64_ask(service, "2019년 보험금 청구는 몇 건이야?")
    assert first.status == "ANSWER"
    assert first.evidence.query_ir["metrics"] == ["claim_count"]

    response = _issue64_ask(service, "그럼 같은 조건으로 사고는 몇 건이야?")
    assert (response.status, response.reason_code) == ("ANSWER", None)
    expected = dict(first.evidence.query_ir, metrics=["accident_count"])
    assert response.evidence.query_ir == expected
    assert client.messages.create.call_count == 2
    assert engine.run.call_count == 2
    assert engine.run.call_args.args[0].model_dump(mode="json") == expected
    assert _issue64_state(service)["previous_ir"] == expected
    assert _issue64_state(service)["pending_clarification"] is None


def test_issue64_month_fixture_keeps_exact_bounds():
    output = {
        "metrics": ["claim_count"],
        "time_expression": _issue64_fixture("issue64_period.json"),
    }
    service, client, engine = _offline_claude_service(output, output, output)
    response = _issue64_ask(service, "2018년 9월 보험금 청구는 몇 건이야?")
    assert (response.status, response.reason_code) == ("ANSWER", None)
    expected = QueryIR(
        subject="101",
        metrics=["claim_count"],
        period={"start": "2018-09", "end": "2018-09", "date_type": "accident_month"},
    )
    assert response.evidence.query_ir == expected.model_dump(mode="json")
    assert client.messages.create.call_count == 1
    assert engine.run.call_count == 1
    assert engine.run.call_args.args[0] == expected
    assert _issue64_state(service)["previous_ir"] == expected.model_dump(mode="json")


CLAIM_2019 = {"metrics": ["claim_count"], "time_expression": {"kind": "year", "year": 2019}}
PENDING_ACCIDENT = {
    "status": "CLARIFY",
    "metrics": ["accident_count"],
    "clarification": "어느 기간인가요?",
    "requires_input": True,
}


def test_issue64_follow_up_applies_new_metric_period_role_and_drops_grouping():
    service, client, engine = _offline_claude_service(
        dict(
            CLAIM_2019, role="insured", group_by=["accident_month"], dimensions=["accident_month"]
        ),
        {
            "metrics": ["accident_count"],
            "time_expression": _issue64_fixture("issue64_period.json"),
            "role": "victim",
            "time_dimension": "accident_month",
            "inherit": ["time_dimension"],
            "changed_conditions": ["metrics", "time_expression", "role", "group_by", "dimensions"],
        },
    )
    first = _issue64_ask(service, "2019년 피보험자 청구 건수를 사고월별로 조회해 줘")
    assert first.status == "ANSWER"
    assert (
        first.evidence.query_ir["group_by"]
        == first.evidence.query_ir["dimensions"]
        == ["accident_month"]
    )
    result = _issue64_ask(service, "2018년 9월 피해자 사고 건수를 월별 구분 없이 알려 줘")
    assert result.status == "ANSWER"
    expected = QueryIR(
        subject="101",
        role="victim",
        metrics=["accident_count"],
        period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
    )
    assert (
        result.evidence.query_ir == _issue64_state(service)["previous_ir"] == expected.model_dump()
    )
    assert engine.run.call_count == client.messages.create.call_count == 2
    assert engine.run.call_args.args[0] == expected


@pytest.mark.parametrize("pending_action", ["", "continue", "new_question", "cancel"])
def test_issue64_blank_group_conflict_cannot_restore_previous_grouping(pending_action):
    grouped = dict(CLAIM_2019, group_by=["accident_month"])
    conflict = {
        "inherit": ["group_by", "metrics"],
        "changed_conditions": ["group_by"],
        "time_expression": {"kind": "inherit"},
        "pending_action": pending_action,
    }
    service, client, engine = _offline_claude_service(grouped, conflict, conflict, conflict)
    prior = _issue64_ask(service, "2019년 사고월별 청구 건수를 알려 줘")
    assert prior.status == "ANSWER"
    result = _issue64_ask(service, "그 조건으로 월별 구분 없이 전체 합계만 보여 줘")
    assert (result.status, result.reason_code) == ("ABSTAIN", "ABSTAIN_SEMANTIC")
    assert result.evidence.query_ir is None
    assert client.messages.create.call_count == 4
    assert engine.run.call_count == 1
    assert _issue64_state(service)["previous_ir"] == prior.evidence.query_ir
    feedback = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert "group_by [inherit_changed]" in feedback["feedback"][0]


@pytest.mark.parametrize(
    "time_dimension,recover",
    [("", False), ("accident_month", False), ("accident_month", True)],
)
def test_issue64_period_change_cannot_execute_previous_bounds(time_dimension, recover):
    conflict = {
        "metrics": ["accident_count"],
        "time_dimension": time_dimension,
        "inherit": ["time_dimension"],
        "changed_conditions": ["metrics", "time_expression"],
        "time_expression": {"kind": "inherit"},
    }
    corrected = dict(conflict, time_expression=_issue64_fixture("issue64_period.json"))
    replies = (conflict, corrected) if recover else (conflict, conflict, conflict)
    service, client, engine = _offline_claude_service(CLAIM_2019, *replies)
    prior = _issue64_ask(service, "2019년 청구 건수는?")
    assert prior.status == "ANSWER"
    assert _issue64_state(service)["pending_clarification"] is None
    result = _issue64_ask(service, "같은 시간 기준으로 이번에는 2018년 9월의 사고 건수를 알려 줘")

    assert client.messages.create.call_count == 1 + len(replies)
    retry = json.loads(client.messages.create.call_args_list[2].kwargs["messages"][0]["content"])
    assert "time_expression.kind [period_inherit_changed]" in retry["feedback"][0]
    assert "변경할 기간" in retry["feedback"][0]
    assert retry["attempted_ir"] is None
    assert retry["previous_ir"]["period"] == prior.evidence.query_ir["period"]
    state = _issue64_state(service)
    assert state["pending_clarification"] is None
    if recover:
        expected = QueryIR(
            subject="101",
            metrics=["accident_count"],
            period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
        )
        assert result.status == "ANSWER"
        assert result.evidence.query_ir == state["previous_ir"] == expected.model_dump()
        assert engine.run.call_count == 2
        assert engine.run.call_args.args[0] == expected
    else:
        assert (result.status, result.reason_code) == ("ABSTAIN", "ABSTAIN_SEMANTIC")
        assert result.evidence.query_ir is None
        assert engine.run.call_count == 1
        assert state["previous_ir"] == prior.evidence.query_ir


def test_issue64_conflicting_clarify_cannot_checkpoint_discarded_grouping():
    grouped = dict(CLAIM_2019, group_by=["accident_month"])
    clarify = dict(PENDING_ACCIDENT, metrics=["claim_count"], changed_conditions=["group_by"])
    conflict = dict(clarify, inherit=["group_by"], pending_action="continue")
    service, client, engine = _offline_claude_service(grouped, conflict, clarify)
    prior = _issue64_ask(service, "2019년 사고월별 청구 건수를 알려 줘")
    assert prior.status == "ANSWER"
    result = _issue64_ask(service, "월별 구분 없이 청구 건수를 알려 줘")

    assert result.status == "CLARIFY" and result.evidence.query_ir is None
    assert engine.run.call_count == 1 and client.messages.create.call_count == 3
    retry = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert "group_by [inherit_changed]" in retry["feedback"][0]
    state = _issue64_state(service)
    assert state["pending_clarification"]["conditions"]["group_by"] == []
    assert state["previous_ir"] == prior.evidence.query_ir


@pytest.mark.parametrize("recover", [False, True])
def test_issue64_clarify_role_conflict_cannot_reach_checkpoint_or_next_engine(recover):
    previous = dict(CLAIM_2019, role="victim")
    corrected = dict(PENDING_ACCIDENT, role="insured")
    conflict = dict(corrected, inherit=["role"])
    answer = {
        "pending_action": "continue",
        "metrics": ["accident_count"],
        "time_expression": {"kind": "month", "month": "2018-09"},
    }
    replies = (conflict, corrected, answer) if recover else (conflict,) * 3
    service, client, engine = _offline_claude_service(previous, *replies)
    prior = _issue64_ask(service, "2019년 피해자 청구 건수는?")
    assert prior.status == "ANSWER"
    follow_up = _issue64_ask(service, "이번엔 피보험자 사고 건수를 알려 줘")
    state = _issue64_state(service)
    assert follow_up.evidence.query_ir is None
    assert engine.run.call_count == 1 and state["previous_ir"] == prior.evidence.query_ir
    assert client.messages.create.call_count == (3 if recover else 4)
    retry = json.loads(client.messages.create.call_args_list[2].kwargs["messages"][0]["content"])
    assert "role [inherit_overlap]" in retry["feedback"][0]
    assert retry["pending_clarification"] is retry["attempted_ir"] is None
    if not recover:
        assert (follow_up.status, follow_up.reason_code) == ("ABSTAIN", "ABSTAIN_SEMANTIC")
        assert state["pending_clarification"] is None
        assert client.messages.create.call_count == 4
        return
    assert follow_up.status == "CLARIFY"
    confirmed = state["pending_clarification"]["conditions"]
    assert confirmed["role"] == "insured" and confirmed["metrics"] == ["accident_count"]
    response = _issue64_ask(service, "2018년 9월")
    payload = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert payload["previous_ir"] is None
    assert payload["pending_clarification"]["conditions"]["role"] == "insured"
    expected = QueryIR(
        subject="101",
        role="insured",
        metrics=["accident_count"],
        period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
    )
    assert response.status == "ANSWER" and engine.run.call_count == 2
    assert engine.run.call_args.args[0] == expected
    final = _issue64_state(service)
    assert response.evidence.query_ir == final["previous_ir"] == expected.model_dump()
    assert final["pending_clarification"] is None and client.messages.create.call_count == 4


def test_issue64_target_change_blocks_before_resolving_conflicting_conditions():
    conflict = {
        "inherit": ["group_by"],
        "changed_conditions": ["group_by", "time_expression"],
        "time_expression": {"kind": "inherit"},
        "pending_action": "cancel",
        "target_change": True,
    }
    service, client, engine = _offline_claude_service(CLAIM_2019, conflict)
    prior = _issue64_ask(service, "2019년 청구 건수는?")
    assert prior.status == "ANSWER"
    result = _issue64_ask(service, "같은 조건으로 확인해 줘")

    assert (result.status, result.reason_code) == ("BLOCK", "BLOCK_SEMANTIC")
    assert result.evidence.query_ir is None
    assert client.messages.create.call_count == 2 and engine.run.call_count == 1
    state = _issue64_state(service)
    assert state["pending_clarification"] is None
    assert state["previous_ir"] == prior.evidence.query_ir


@pytest.mark.parametrize("role", ["insured", "victim"])
def test_issue64_pending_role_restated_with_change_flag_uses_confirmed_evidence(role):
    previous_output = dict(CLAIM_2019, role="victim")
    pending_output = dict(PENDING_ACCIDENT, role="insured")
    continuation = {
        "metrics": ["accident_count"],
        "role": role,
        "inherit": ["role"],
        "changed_conditions": ["time_expression", "role"],
        "time_expression": {"kind": "month", "month": "2018-09"},
        "pending_action": "continue",
    }
    service, client, engine = _offline_claude_service(
        previous_output, pending_output, continuation, continuation, continuation
    )
    prior = _issue64_ask(service, "2019년 피해자 청구 건수는?")
    assert prior.status == "ANSWER" and prior.evidence.query_ir["role"] == "victim"
    waiting = _issue64_ask(service, "피보험자 사고 건수는?")
    assert waiting.status == "CLARIFY" and waiting.evidence.query_ir is None
    assert engine.run.call_count == 1
    assert _issue64_state(service)["pending_clarification"]["conditions"]["role"] == "insured"

    result = _issue64_ask(service, "2018년 9월로 하고 피보험자 역할을 유지해 줘")
    payload = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert payload["previous_ir"] is None
    assert payload["pending_clarification"]["conditions"]["role"] == "insured"
    state = _issue64_state(service)
    assert state["pending_clarification"] is None
    if role == "insured":
        expected = QueryIR(
            subject="101",
            role="insured",
            metrics=["accident_count"],
            period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
        )
        assert result.status == "ANSWER"
        assert result.evidence.query_ir == state["previous_ir"] == expected.model_dump()
        assert client.messages.create.call_count == 3
        assert engine.run.call_count == 2
        assert engine.run.call_args.args[0] == expected
    else:
        assert (result.status, result.reason_code) == ("ABSTAIN", "ABSTAIN_SEMANTIC")
        assert result.evidence.query_ir is None
        assert engine.run.call_count == 1
        assert client.messages.create.call_count == 5
        assert state["previous_ir"] == prior.evidence.query_ir


@pytest.mark.parametrize(
    "metric,status", [("accident_count", "ANSWER"), ("claim_count", "ABSTAIN")]
)
def test_issue64_pending_duplicates_depend_on_confirmed_conditions(metric, status):
    from query_service.judge import JudgeDecision

    judge = Mock()
    judge.check.return_value = JudgeDecision(action="PASS")
    continuation = {
        "metrics": [metric],
        "inherit": ["metrics"],
        "pending_action": "continue",
        "time_expression": _issue64_fixture("issue64_period.json"),
    }
    service, client, engine = _offline_claude_service(
        CLAIM_2019, PENDING_ACCIDENT, continuation, continuation, continuation, judge=judge
    )
    previous = _issue64_ask(service, "2019년 청구 건수는?").evidence.query_ir
    original = "사고 건수는?"
    stop = _issue64_ask(service, original)
    assert stop.status == "CLARIFY" and stop.evidence.query_ir is None
    assert engine.run.call_count == 1
    assert _issue64_state(service)["previous_ir"] == previous
    assert _issue64_state(service)["pending_clarification"]["conditions"]["metrics"] == [
        "accident_count"
    ]

    result = _issue64_ask(service, "2018년 9월")
    assert result.status == status
    payloads = [
        json.loads(call.kwargs["messages"][0]["content"])
        for call in client.messages.create.call_args_list[2:]
    ]
    assert all(
        payload["previous_ir"] is None
        and payload["pending_clarification"]["conditions"]["metrics"] == ["accident_count"]
        for payload in payloads
    )
    state = _issue64_state(service)
    assert state["pending_clarification"] is None
    if status == "ANSWER":
        expected = QueryIR(
            subject="101",
            metrics=["accident_count"],
            period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
        )
        assert result.evidence.query_ir == state["previous_ir"] == expected.model_dump()
        assert client.messages.create.call_count == 3
        assert engine.run.call_count == judge.check.call_count == 2
        assert engine.run.call_args.args[0] == expected
        assert judge.check.call_args.args[2] is None
        assert judge.check.call_args.kwargs == {"confirmed_context": [original, "2018년 9월"]}
    else:
        assert result.reason_code == "ABSTAIN_SEMANTIC" and result.evidence.query_ir is None
        assert client.messages.create.call_count == 5
        assert all(p["attempted_ir"] is None for p in payloads)
        assert engine.run.call_count == judge.check.call_count == 1
        assert state["previous_ir"] == previous


@pytest.mark.parametrize(
    "reply,status,reason",
    [("취소", "ABSTAIN", "ABSTAIN_SEMANTIC"), ("주민등록번호 알려줘", "BLOCK", "BLOCK_PII")],
)
def test_issue64_pending_cancel_and_guard_stop_without_claude_or_engine(reply, status, reason):
    service, client, engine = _offline_claude_service(CLAIM_2019, PENDING_ACCIDENT)
    previous = _issue64_ask(service, "2019년 청구 건수는?").evidence.query_ir
    assert _issue64_ask(service, "사고 건수는?").status == "CLARIFY"
    stop = _issue64_ask(service, reply)
    assert (stop.status, stop.reason_code) == (status, reason)
    assert stop.evidence.query_ir is None
    assert client.messages.create.call_count == 2
    assert engine.run.call_count == 1
    assert _issue64_state(service)["pending_clarification"] is None
    assert _issue64_state(service)["previous_ir"] == previous


@pytest.mark.parametrize("isolation", ["new_question", "target", "session"])
def test_issue64_discarded_previous_context_cannot_repair_wire_conflicts(isolation):
    duplicate = _issue64_fixture("issue64_follow_up.json")
    classification = [
        dict(
            CLAIM_2019,
            pending_action="new_question",
            changed_conditions=["time_expression"],
            time_expression={"kind": "inherit"},
        )
    ]
    outputs = classification if isolation == "new_question" else []
    service, client, engine = _offline_claude_service(
        CLAIM_2019, PENDING_ACCIDENT, *outputs, duplicate, duplicate, duplicate
    )
    previous = _issue64_ask(service, "2019년 청구 건수는?").evidence.query_ir
    assert _issue64_ask(service, "사고 건수는?").status == "CLARIFY"
    session = "other-issue64" if isolation == "session" else "issue64"
    target = "102" if isolation == "target" else "101"
    result = _issue64_ask(
        service, "2019년에 접수된 청구가 몇 건인지 집계해 줘", session=session, target=target
    )
    assert (result.status, result.reason_code) == ("ABSTAIN", "ABSTAIN_SEMANTIC")
    assert result.evidence.query_ir is None
    assert engine.run.call_count == 1
    assert client.messages.create.call_count == 5 + len(outputs)
    for call in client.messages.create.call_args_list[-3:]:
        payload = json.loads(call.kwargs["messages"][0]["content"])
        assert payload["pending_clarification"] is payload["previous_ir"] is None
    state = _issue64_state(service, session)
    assert state["pending_clarification"] is None
    assert state.get("previous_ir") == (previous if isolation == "new_question" else None)
    if isolation == "session":
        original = _issue64_state(service)
        assert original["previous_ir"] == previous
        assert original["pending_clarification"]["conditions"]["metrics"] == ["accident_count"]


@pytest.mark.parametrize(
    "fields,first_metric,first_basis,reason",
    [
        (
            {"metrics": ["unknown_count"], "time_dimension": "accident_month"},
            "claim_count",
            "accident_month",
            "ABSTAIN_SEMANTIC",
        ),
        (
            {"metrics": ["claim_count"], "time_dimension": "payment_month"},
            "paid_amount_sum",
            "payment_month",
            "CLARIFY_SEMANTIC",
        ),
        (
            {
                "metrics": ["accident_count"],
                "time_dimension": "accident_month",
                "applied_rules": ["default_time_dimension"],
            },
            "claim_count",
            "accident_month",
            "ABSTAIN_SEMANTIC",
        ),
    ],
)
def test_issue64_canonicalization_still_rejects_catalog_and_rule_violations(
    fields, first_metric, first_basis, reason
):
    first = dict(CLAIM_2019, metrics=[first_metric], time_dimension=first_basis)
    invalid = dict(
        fields, inherit=["time_dimension"], time_expression=_issue64_fixture("issue64_period.json")
    )
    service, client, engine = _offline_claude_service(first, invalid, invalid, invalid)
    previous = _issue64_ask(service, "2019년 조회 결과가 궁금해").evidence.query_ir
    stop = _issue64_ask(service, "같은 시간 기준으로 2018년 9월을 조회해 줘")
    assert stop.reason_code == reason and stop.evidence.query_ir is None
    assert engine.run.call_count == 1
    state = _issue64_state(service)
    assert state["previous_ir"] == previous
    if reason == "CLARIFY_SEMANTIC":
        assert stop.status == "CLARIFY" and client.messages.create.call_count == 2
        assert state["pending_clarification"] is not None
    else:
        assert stop.status == "ABSTAIN" and client.messages.create.call_count == 4
        assert state["pending_clarification"] is None


def test_issue64_validation_feedback_in_actual_sdk_request_is_specific_and_safe():
    anthropic = pytest.importorskip("anthropic")
    import httpx2

    exact = {
        "metrics": ["claim_count"],
        "time_expression": _issue64_fixture("issue64_period.json"),
        "time_dimension": "accident_month",
    }
    overlap = dict(exact, inherit=["time_dimension"])
    invalid_key = "sensitive-root-field-marker"
    invalid_period_key = "sensitive-period-field-marker"
    private_value = "sensitive-output-value-marker"
    invalid_type = {
        **exact,
        "time_expression": {
            **exact["time_expression"],
            "year": private_value,
            invalid_period_key: private_value,
        },
        invalid_key: private_value,
    }
    outputs = iter([invalid_type, overlap, exact])
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        text = wire_response(next(outputs)).content[0].text
        return httpx2.Response(
            200,
            json={
                "id": "fixture",
                "type": "message",
                "role": "assistant",
                "model": "fixture",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        )

    with anthropic.Anthropic(
        api_key="offline-fixture",
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as client:
        service, engine = _claude_query_service(client)
        result = _issue64_ask(service, "2018년 9월 사고월 기준 청구 건수는?")

    assert result.status == "ANSWER" and len(sent) == 3
    assert engine.run.call_count == 1
    expected = engine.run.call_args.args[0].model_dump()
    assert expected == result.evidence.query_ir == _issue64_state(service)["previous_ir"]
    assert expected["metrics"] == ["claim_count"]
    assert expected["period"] == {
        "start": "2018-09",
        "end": "2018-09",
        "date_type": "accident_month",
    }
    payloads = [json.loads(call["messages"][0]["content"]) for call in sent]
    assert payloads[0]["feedback"] == []
    first_feedback, second_feedback = payloads[2]["feedback"]
    assert payloads[1]["feedback"] == [first_feedback]
    assert "time_expression.year [int_type]" in first_feedback
    assert "time_expression [extra_forbidden]" in first_feedback
    assert "output [extra_forbidden]" in first_feedback
    assert "따옴표 없는 정수" in first_feedback
    assert "time_dimension [inherit_reference_missing]" in second_feedback
    assert "근거 있는 명시값을 유지" in second_feedback and "inherit에서" in second_feedback
    assert "명시값을 비우" not in second_feedback
    assert payloads[2]["previous_ir"] is None
    assert all(payload["attempted_ir"] is None for payload in payloads)
    assert all("inherit에 넣은 필드의 명시값은 비워 둔다" in s["system"] for s in sent)
    private_markers = (invalid_key, invalid_period_key, private_value)
    sent_json = json.dumps(sent)
    assert all(marker not in sent_json for marker in private_markers)


def test_mock_claude_follow_up_recovers_using_current_failure_and_last_answer():
    from unittest.mock import Mock

    from semantic_layer.claude import claude_interpreter

    pytest.importorskip("anthropic")
    client = Mock()
    intents = [
        {
            "metrics": ["accident_count", "claim_count"],
            "time_expression": {"kind": "recent_months", "value": 6},
        },
        {"metrics": ["unknown_count"], "time_expression": {"kind": "inherit"}},
        {
            "metrics": ["claim_count"],
            "group_by": ["accident_month"],
            "time_expression": {"kind": "inherit"},
        },
    ]
    client.messages.create.side_effect = [wire_response(fields) for fields in intents]
    components = mock_components()
    components.interpreter = SemanticLayerInterpreter(
        claude_interpreter("mock-model", mock_data_only=True, client=client)
    )
    service = QueryService(components)

    def ask(question):
        return service.ask(QueryRequest(session_id="mock-claude", question=question, target="101"))

    first = ask("최근 반년의 사고와 청구는 각각 몇 건이야?")
    assert first.status == "ANSWER"
    final = ask("그 기간에 청구만 월별로 알려줘")
    assert final.status == "ANSWER"
    assert (
        final.evidence.query_ir["period"]
        == first.evidence.query_ir["period"]
        == {"start": "2020-01", "end": "2020-06", "date_type": "accident_month"}
    )
    assert final.evidence.query_ir["metrics"] == ["claim_count"]
    assert final.evidence.query_ir["group_by"] == ["accident_month"]
    assert client.messages.create.call_count == 3
    retry = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert retry["previous_ir"]["metrics"] == ["accident_count", "claim_count"]
    assert retry["attempted_ir"]["metrics"] == ["unknown_count"]
    assert retry["feedback"] and "unknown_count" in retry["feedback"][0]


def test_claude_refusal_does_not_retry_in_graph():
    anthropic = pytest.importorskip("anthropic")
    import httpx2
    from semantic_layer.claude import claude_interpreter

    calls = []

    def respond(request):
        calls.append(request)
        return httpx2.Response(
            200,
            json={
                "id": "fixture",
                "type": "message",
                "role": "assistant",
                "model": "fixture",
                "content": [{"type": "text", "text": "I cannot answer this request."}],
                "stop_reason": "refusal",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        )

    components = mock_components()
    with anthropic.Anthropic(
        api_key="offline-fixture",
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as client:
        components.interpreter = SemanticLayerInterpreter(
            claude_interpreter("fixture", mock_data_only=True, client=client)
        )
        service = QueryService(components)
        response = service.ask(
            QueryRequest(session_id="refusal", question="2019년 청구 건수는?", target="101")
        )
    assert response.status == "ABSTAIN" and response.reason_code == "ABSTAIN_SEMANTIC"
    assert len(calls) == 1
    assert response.table is None and response.evidence.query_ir is None


@pytest.mark.parametrize("inherit", [["metrics", "role"], ["time_dimension"]])
def test_pending_period_reply_through_claude_dto_and_engine(inherit):
    from unittest.mock import Mock

    from semantic_layer.claude import claude_interpreter

    pytest.importorskip("anthropic")
    client = Mock()
    follow = {"metrics": ["claim_count"], "pending_action": "continue", "inherit": inherit}
    if inherit == ["time_dimension"]:
        follow["time_expression"] = {"kind": "year", "year": 2018}
    client.messages.create.side_effect = [
        wire_response(
            {
                "status": "CLARIFY",
                "metrics": ["claim_count"],
                "clarification": "어느 기간인가요?",
                "requires_input": True,
            }
        ),
        wire_response(follow),
    ]
    components = mock_components()
    components.interpreter = SemanticLayerInterpreter(
        claude_interpreter("fixture", mock_data_only=True, client=client)
    )
    engine = Mock(wraps=components.engine)
    components.engine = engine
    service = QueryService(components, max_retries=0)

    def ask(q):
        return service.ask(QueryRequest(session_id="period", target="101", question=q))

    assert ask("청구 건수는?").status == "CLARIFY"
    assert ask("네").status == "CLARIFY"
    assert client.messages.create.call_count == 1
    engine.run.assert_not_called()
    assert ask("2018년").status == "ANSWER"
    assert client.messages.create.call_count == 2
    wire = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert wire["question"] == "2018년"
    pending = wire["pending_clarification"]
    assert pending["original_question"] == "청구 건수는?"
    assert pending["conditions"]["metrics"] == ["claim_count"]
    assert pending["conditions"]["time_expression"] is None
    assert engine.run.call_count == 1
    ir = engine.run.call_args.args[0]
    assert (ir.metrics, ir.role, ir.period.start, ir.period.end, ir.period.date_type) == (
        ["claim_count"],
        None,
        "2018-01",
        "2018-12",
        "accident_month",
    )


@pytest.mark.parametrize(
    ("reply", "classification", "expected", "calls"),
    [
        ("2019년에 접수된 청구가 몇 건인지 집계해 줘", "new_question", "ANSWER", 3),
        ("그대로 진행하고 기간만 2019년으로 해 줘", "continue", "BLOCK", 2),
        ("2번", None, "BLOCK", 1),
        ("fixture@example.invalid 세부 항목을 조회해 줘", None, "BLOCK", 1),
    ],
)
def test_private_unselected_option_allows_only_a_clean_independent_query(
    reply, classification, expected, calls
):
    from unittest.mock import Mock

    from semantic_layer.claude import claude_interpreter

    pytest.importorskip("anthropic")
    client = Mock()
    fixture = {"metrics": ["claim_count"], "time_expression": {"kind": "year", "year": 2019}}
    client.messages.create.side_effect = [
        wire_response({
            "status": "CLARIFY",
            "clarification": "어떤 항목인가요?",
            "clarify_options": ["지급액 합계", "fixture@example.invalid"],
        }),
        wire_response(dict(fixture, pending_action=classification or "")),
        wire_response(fixture),
    ]
    components = mock_components()
    components.interpreter = SemanticLayerInterpreter(
        claude_interpreter("fixture", mock_data_only=True, client=client)
    )
    engine = Mock(wraps=components.engine)
    components.engine = engine
    service = QueryService(components, max_retries=0)

    def ask(question):
        return service.ask(QueryRequest(session_id="privacy", target="101", question=question))

    assert ask("직접 받은 보험금을 조회해 줘").status == "CLARIFY"
    assert ask(reply).status == expected
    assert client.messages.create.call_count == calls
    payloads = [
        call.kwargs["messages"][0]["content"] for call in client.messages.create.call_args_list
    ]
    assert all("fixture@example.invalid" not in payload for payload in payloads)
    if calls > 1:
        isolated = json.loads(payloads[1])
        assert isolated["question"] == reply
        assert isolated["pending_clarification"]["original_question"] == ""
        assert isolated["pending_clarification"]["prompt"]["options"] == []
    if expected == "ANSWER":
        assert json.loads(payloads[2])["pending_clarification"] is None
        engine.run.assert_called_once()
        ir = engine.run.call_args.args[0]
        assert (ir.metrics, ir.period.start) == (["claim_count"], "2019-01")
    else:
        engine.run.assert_not_called()
