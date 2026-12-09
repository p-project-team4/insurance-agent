"""Judge 노드를 그래프에 연결한 흐름 테스트 (#26).

Claude 대신 정해 둔 판정을 돌려주는 가짜 Judge를 쓴다.
"""

from __future__ import annotations

import pytest
from insurance_common import QueryIR

from query_service import wiring
from query_service.contracts import InternalStatus, QueryRequest
from query_service.graph.state import LOG_FIELDS
from query_service.judge import JudgeDecision, JudgeService, JudgeVerdict
from query_service.mocks import mock_components
from query_service.ports import Interpretation
from query_service.service import QueryService

PASS = JudgeDecision(action="PASS", message="질문과 같음")
RETRY = JudgeDecision(
    action="RETRY",
    failure_code="JUDGE_TIME_BASIS_CONFUSION",
    message="질문은 사고월 기준인데 IR은 지급월 기준",
    error_types=("TIME_BASIS_CONFUSION",),
)
CLARIFY = JudgeDecision(
    action="CLARIFY",
    reason_code="CLARIFY_AMBIGUOUS_IR",
    message="어느 달 기준으로 볼까요?",
    clarify_options=("사고월 기준", "지급월 기준"),
)
ABSTAIN = JudgeDecision(
    action="ABSTAIN", reason_code="ABSTAIN_JUDGE_FAILED", message="검증하지 못했습니다."
)


class FakeJudge:
    """정해 둔 판정을 차례로 돌려주고, 받은 입력을 기록한다 (다 쓰면 PASS)."""

    def __init__(self, *decisions: JudgeDecision) -> None:
        self.decisions = list(decisions)
        self.calls: list[dict] = []

    def check(self, question, query_ir, previous_ir=None):
        self.calls.append({"question": question, "query_ir": query_ir, "previous_ir": previous_ir})
        return self.decisions.pop(0) if self.decisions else PASS


class RecordingInterpreter:
    def __init__(self) -> None:
        self.feedback: list[list[str]] = []

    def interpret(self, question, target, history, previous_ir, feedback, attempted_ir=None):
        self.feedback.append(list(feedback))
        ir = QueryIR(subject=target, metrics=["claim_count"])
        return Interpretation(status=InternalStatus.RESOLVED, query_ir=ir)


def make_service(judge: FakeJudge | None, interpreter=None) -> QueryService:
    components = mock_components()
    components.judge = judge
    if interpreter is not None:
        components.interpreter = interpreter
    return QueryService(components)


def ask(service: QueryService, question: str = "지급은 어떻게 나갔어?", session_id: str = "j"):
    return service.ask(QueryRequest(session_id=session_id, question=question, target="A"))


def state_of(service: QueryService, session_id: str = "j") -> dict:
    return service.graph.get_state({"configurable": {"thread_id": session_id}}).values


def test_without_judge_graph_is_unchanged() -> None:
    """judge가 없으면(B1) 노드를 넣지 않는다. 기존 흐름과 같다."""
    service = make_service(None)
    assert ask(service).status == "ANSWER"
    assert "judge" not in state_of(service)["node_trace"]


def test_pass_goes_to_engine() -> None:
    judge = FakeJudge(PASS)
    service = make_service(judge)
    response = ask(service)
    trace = state_of(service)["node_trace"]
    assert response.status == "ANSWER"
    assert trace.index("interpret") < trace.index("judge") < trace.index("engine")
    assert judge.calls[0]["previous_ir"] is None


def test_retry_reinterprets_with_reason_then_answers() -> None:
    judge = FakeJudge(RETRY, PASS)
    interpreter = RecordingInterpreter()
    service = make_service(judge, interpreter)
    response = ask(service)
    state = state_of(service)
    assert response.status == "ANSWER"
    assert state["node_trace"].count("interpret") == 2
    assert state["node_trace"].count("engine") == 1  # RETRY 판정 때는 엔진을 부르지 않는다
    assert state["retry_reasons"] == ["JUDGE_TIME_BASIS_CONFUSION"]
    # 재해석에 Judge의 이유 문장이 feedback으로 간다
    assert interpreter.feedback[-1] == ["질문은 사고월 기준인데 IR은 지급월 기준"]
    assert [j["action"] for j in state["judge"]] == ["RETRY", "PASS"]


def test_repeated_retry_ends_in_abstain_judge_failed() -> None:
    judge = FakeJudge(RETRY, RETRY, RETRY)
    service = make_service(judge)
    response = ask(service)
    state = state_of(service)
    assert response.status == "ABSTAIN"
    assert response.reason_code == "ABSTAIN_JUDGE_FAILED"
    assert "engine" not in state["node_trace"]
    assert response.answer == "" and response.table is None


def test_clarify_stops_with_options() -> None:
    service = make_service(FakeJudge(CLARIFY))
    response = ask(service)
    state = state_of(service)
    assert response.status == "CLARIFY"
    assert response.reason_code == "CLARIFY_AMBIGUOUS_IR"
    assert response.clarify_options == ["사고월 기준", "지급월 기준"]
    assert "engine" not in state["node_trace"]
    assert response.evidence.query_ir is None  # 확정되지 않은 IR은 응답에 넣지 않는다
    assert state["judge"][0]["query_ir"] is not None  # 판정한 IR은 로그 기록에 남는다


def test_judge_failure_abstains() -> None:
    service = make_service(FakeJudge(ABSTAIN))
    response = ask(service)
    assert response.status == "ABSTAIN" and response.reason_code == "ABSTAIN_JUDGE_FAILED"
    assert "engine" not in state_of(service)["node_trace"]


def test_previous_ir_is_passed_to_judge_on_follow_up() -> None:
    judge = FakeJudge()
    service = make_service(judge)
    ask(service)
    ask(service, "그럼 청구는?")
    assert judge.calls[0]["previous_ir"] is None
    assert judge.calls[1]["previous_ir"] is not None


def test_judge_records_reset_each_turn_and_are_logged() -> None:
    service = make_service(FakeJudge(RETRY, PASS, PASS))
    ask(service)
    ask(service)
    assert len(state_of(service)["judge"]) == 1
    assert "judge" in LOG_FIELDS


def test_judge_service_works_as_graph_judge() -> None:
    """실제 JudgeService에 가짜 judge 함수를 넣어도 그래프에서 돈다."""
    verdict = JudgeVerdict(verdict="PASS", reason="같음")
    service = make_service(JudgeService(lambda request: verdict))
    assert ask(service).status == "ANSWER"


def test_duplicate_clarify_options_are_rejected() -> None:
    """같은 선택지 두 개는 고를 수 없으므로 판정 형식 오류(→ 판정 실패)로 본다."""
    with pytest.raises(ValueError):
        JudgeVerdict(verdict="CLARIFY", reason="?", clarify_options=["사고월 기준", "사고월 기준 "])


# ---------------------------------------------------------------- 설정(wiring)
def test_judge_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wiring.JUDGE_ENV, raising=False)
    assert wiring.default_components().judge is None


def test_judge_claude_needs_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.JUDGE_ENV, "claude")
    for env in wiring.JUDGE_MODEL_ENVS:
        monkeypatch.delenv(env, raising=False)
    with pytest.raises(ValueError):
        wiring.default_components()


def test_judge_claude_needs_claude_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    """해석기가 mock(로컬)이면 Judge만 질문을 밖으로 보내지 않도록 막는다."""
    monkeypatch.setenv(wiring.JUDGE_ENV, "claude")
    monkeypatch.setenv("QUERY_SERVICE_JUDGE_MODEL", "test-model")
    monkeypatch.setenv("QUERY_SERVICE_MOCK_DATA_ONLY", "true")
    monkeypatch.delenv(wiring.INTERPRETER_ENV, raising=False)
    with pytest.raises(ValueError, match=wiring.INTERPRETER_ENV):
        wiring.default_components()


def test_judge_record_has_no_free_text_reason() -> None:
    """감사 로그에 남는 판정 기록에는 Judge의 이유 문장을 넣지 않는다."""
    service = make_service(FakeJudge(RETRY, PASS))
    ask(service)
    for record in state_of(service)["judge"]:
        assert set(record) == {"query_ir", "action", "error_types"}


def test_judge_claude_needs_mock_data_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.JUDGE_ENV, "claude")
    monkeypatch.setenv(wiring.INTERPRETER_ENV, "claude")
    monkeypatch.setenv("QUERY_SERVICE_CLAUDE_MODEL", "test-model")
    monkeypatch.setenv("QUERY_SERVICE_JUDGE_MODEL", "test-model")
    monkeypatch.delenv("QUERY_SERVICE_MOCK_DATA_ONLY", raising=False)
    with pytest.raises(ValueError, match="모의 데이터"):
        wiring.default_components()


def test_unknown_judge_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.JUDGE_ENV, "gpt")
    with pytest.raises(ValueError):
        wiring.default_components()


class FixedIRInterpreter:
    """정해 둔 IR을 돌려주는 해석기 (재해석해도 같은 IR)."""

    def __init__(self, date_type: str) -> None:
        self.date_type = date_type
        self.calls = 0

    def interpret(self, question, target, history, previous_ir, feedback, attempted_ir=None):
        from insurance_common import Period

        self.calls += 1
        ir = QueryIR(
            subject=target,
            metrics=["claim_count"],
            period=Period(start="2018-09", end="2018-09", date_type=self.date_type),
        )
        return Interpretation(
            status=InternalStatus.RESOLVED, query_ir=ir, applied_rules=["해석 규칙"]
        )


def time_basis_judge() -> JudgeService:
    verdict = JudgeVerdict(
        verdict="RETRY", error_types=["TIME_BASIS_CONFUSION"], reason="질문은 청구 접수월입니다."
    )
    return JudgeService(lambda request: verdict)


def test_unfixable_time_basis_retry_answers_with_notice() -> None:
    """#72: 청구 건수(사고발생월 기준만 있음)를 Judge가 기간 기준으로 막아도 답하고 안내한다."""
    interpreter = FixedIRInterpreter("accident_month")
    service = make_service(time_basis_judge(), interpreter)
    response = ask(service, "2018년 9월 보험금 청구는 몇 건이야?")
    state = state_of(service)

    assert response.status == "ANSWER"
    assert interpreter.calls == 1  # 재해석하지 않는다
    assert response.evidence.applied_rules[0] == "해석 규칙"
    assert (
        "보험금 청구 건수는 사고발생월 기준으로만 집계할 수 있어 사고발생월 기준으로 조회했습니다."
        in response.evidence.applied_rules
    )
    assert state["judge"] == [
        {
            "query_ir": state["judge"][0]["query_ir"],
            "action": "PASS",
            "error_types": ["TIME_BASIS_CONFUSION"],
            "override": "SINGLE_TIME_BASIS",
        }
    ]
    assert state.get("retry_reasons", []) == []


def test_wrong_time_basis_is_still_retried() -> None:
    """허용되지 않은 기준(지급월)이 들어간 IR은 그대로 재해석하고, 한도를 넘으면 보류한다."""
    interpreter = FixedIRInterpreter("payment_month")
    service = make_service(time_basis_judge(), interpreter)
    response = ask(service, "2018년 9월 보험금 청구는 몇 건이야?")

    assert response.status == "ABSTAIN"
    assert interpreter.calls == 3
    assert all("override" not in j for j in state_of(service)["judge"])


def test_wrong_month_is_still_retried() -> None:
    """질문은 9월인데 IR이 10월이면 기간 기준 RETRY를 PASS로 바꾸지 않는다."""

    class OctoberInterpreter(FixedIRInterpreter):
        def interpret(self, question, target, history, previous_ir, feedback, attempted_ir=None):
            from insurance_common import Period

            self.calls += 1
            ir = QueryIR(
                subject=target,
                metrics=["claim_count"],
                period=Period(start="2018-10", end="2018-10", date_type="accident_month"),
            )
            return Interpretation(status=InternalStatus.RESOLVED, query_ir=ir)

    interpreter = OctoberInterpreter("accident_month")
    service = make_service(time_basis_judge(), interpreter)
    response = ask(service, "2018년 9월 보험금 청구는 몇 건이야?")

    assert response.status == "ABSTAIN" and interpreter.calls == 3
    assert all("override" not in j for j in state_of(service)["judge"])


def test_group_by_without_request_is_reinterpreted() -> None:
    """Judge가 PASS를 내도, 질문에 없는 group_by가 붙은 해석은 재해석시킨다."""

    class GroupThenFix:
        def __init__(self) -> None:
            self.feedback: list[list[str]] = []

        def interpret(self, question, target, history, previous_ir, feedback, attempted_ir=None):
            from insurance_common import Period

            self.feedback.append(list(feedback))
            ir = QueryIR(
                subject=target,
                metrics=["accident_count"],
                period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
                group_by=[] if feedback else ["accident_month"],
            )
            return Interpretation(status=InternalStatus.RESOLVED, query_ir=ir)

    interpreter = GroupThenFix()
    passing = JudgeService(lambda request: JudgeVerdict(verdict="PASS", reason="같음"))
    service = make_service(passing, interpreter)
    response = ask(service, "2019년 사고는 몇 건이야?")
    state = state_of(service)

    assert response.status == "ANSWER"
    assert state["retry_reasons"] == ["JUDGE_EXTRA_CONDITION"]
    assert "group_by" in interpreter.feedback[-1][0]
    assert [(j["action"], j.get("override")) for j in state["judge"]] == [
        ("RETRY", "GROUP_BY_WITHOUT_REQUEST"),
        ("PASS", None),
    ]
    assert response.evidence.query_ir["group_by"] == []
