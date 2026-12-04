"""시맨틱 레이어 어댑터 테스트. Claude 대신 가짜 interpreter를 넣는다."""

from __future__ import annotations

import json

import pytest
from semantic_layer import SemanticResult

from query_service import wiring
from query_service.adapters.semantic import SemanticLayerInterpreter, to_interpretation
from query_service.contracts import InternalStatus, QueryRequest
from query_service.mocks import MockInterpreter, mock_components
from query_service.ports import QueryIR
from query_service.service import QueryService


class FakeInterpreter:
    """semantic_layer Interpreter 형식 (prompt, request_json) → SemanticResult.

    받은 요청을 기록하고, result가 없으면 대상자를 그대로 쓴 RESOLVED를 돌려준다.
    """

    def __init__(self, result: dict | None = None) -> None:
        self.result = result
        self.requests: list[dict] = []

    def __call__(self, prompt: str, request_json: str) -> SemanticResult:
        request = json.loads(request_json)
        self.requests.append(request)
        if self.result is not None:
            return SemanticResult.model_validate(self.result)
        ir = {"subject": request["target_id"], "metrics": ["demo_count"]}
        return SemanticResult(status="RESOLVED", query_ir=ir, applied_rules=["demo_scope"])


def interp(fake: FakeInterpreter, **kwargs) -> SemanticLayerInterpreter:
    return SemanticLayerInterpreter(fake, **kwargs)


def test_resolved_becomes_query_ir() -> None:
    fake = FakeInterpreter()
    result = interp(fake).interpret("청구 몇 건이야", "A", [], None, [])
    assert result.status is InternalStatus.RESOLVED
    assert result.query_ir == QueryIR(subject="A", metrics=["demo_count"])
    assert result.applied_rules == ["demo_scope"]
    assert fake.requests[0] == {
        "question": "청구 몇 건이야",
        "target_id": "A",
        "data_reference_month": "2020-06",  # config.DATA_END
        "previous_ir": None,
    }


def test_previous_ir_is_sent_to_semantic_layer() -> None:
    fake = FakeInterpreter()
    prev = QueryIR(subject="A", metrics=["demo_count"])
    interp(fake).interpret("그럼 월별로는?", "A", [], prev, [])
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
    out = interp(FakeInterpreter(result)).interpret("질문", "A", [], None, [])
    assert out.status == status
    assert out.reason_code == code
    assert out.message == message
    assert out.query_ir is None


def test_semantic_layer_guards_are_kept() -> None:
    """resolve()의 검사(대상 변경 BLOCK, 모르는 지표 ABSTAIN)가 어댑터를 지나도 유지된다."""
    other = {"status": "RESOLVED", "query_ir": {"subject": "B", "metrics": ["demo_count"]}}
    assert interp(FakeInterpreter(other)).interpret("q", "A", [], None, []).status == "BLOCK"
    unknown = {"status": "RESOLVED", "query_ir": {"subject": "A", "metrics": ["claim_count"]}}
    assert interp(FakeInterpreter(unknown)).interpret("q", "A", [], None, []).status == "ABSTAIN"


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
    first = service.ask(QueryRequest(session_id="sem", question="청구 몇 건이야", target="A"))
    service.ask(QueryRequest(session_id="sem", question="그럼 월별로는?", target="A"))
    assert first.status == "ANSWER"
    assert first.evidence.query_ir == {
        "subject": "A", "role": None, "metrics": ["demo_count"],
        "dimensions": [], "period": None, "group_by": [],
    }  # fmt: skip
    assert "demo_scope" in first.evidence.applied_rules
    assert fake.requests[0]["previous_ir"] is None
    assert fake.requests[1]["previous_ir"]["subject"] == "A"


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

    def fake_claude_interpreter(model: str):
        calls.append(model)
        return FakeInterpreter()

    monkeypatch.setattr(semantic_layer.claude, "claude_interpreter", fake_claude_interpreter)
    monkeypatch.setenv(wiring.INTERPRETER_ENV, "claude")
    monkeypatch.setenv("QUERY_SERVICE_CLAUDE_MODEL", "test-model")
    components = wiring.default_components()
    assert isinstance(components.interpreter, SemanticLayerInterpreter)
    assert calls == ["test-model"]


def test_unknown_interpreter_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.INTERPRETER_ENV, "gpt")
    with pytest.raises(ValueError):
        wiring.default_components()
