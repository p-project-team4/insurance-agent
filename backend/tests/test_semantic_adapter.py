"""시맨틱 레이어 어댑터 테스트. Claude 대신 가짜 interpreter를 넣는다."""

from __future__ import annotations

import json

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
    result = interp(fake).interpret("청구 몇 건이야", "101", [], None, [])
    assert result.status is InternalStatus.RESOLVED
    assert result.query_ir == QueryIR(
        subject="101",
        metrics=["claim_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )
    assert "distinguish_accident_claim" in result.applied_rules
    assert result.semantic.time_basis
    assert fake.requests[0] == {
        "question": "청구 몇 건이야",
        "pending_clarification": None,
        "target_id": "101",
        "data_reference_month": "2020-06",  # config.DATA_END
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
    first = service.ask(QueryRequest(session_id="sem", question="청구 몇 건이야", target="101"))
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
