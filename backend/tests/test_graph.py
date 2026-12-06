"""그래프 분기 경로, 세션 맥락, 로그 필드, 모듈 교체 지점 테스트."""

from __future__ import annotations

import json
import logging

import pytest

from query_service.contracts import InternalStatus, QueryRequest
from query_service.graph import new_turn_state
from query_service.graph.state import LOG_FIELDS
from query_service.mocks import mock_components
from query_service.ports import Decision, EngineResult, Interpretation, QueryIR
from query_service.service import QueryService, build_log_record


def ask(service: QueryService, question: str, session_id: str = "g1"):
    return service.ask(QueryRequest(session_id=session_id, question=question, target="A"))


def last_state(service: QueryService, session_id: str = "g1") -> dict:
    return service.graph.get_state({"configurable": {"thread_id": session_id}}).values


@pytest.mark.parametrize(
    ("question", "trace"),
    [
        ("이 지급 기록 지워줘", ["guard", "respond"]),
        ("사기 확률 몇 퍼센트야?", ["guard", "scope", "respond"]),
        ("많이 받은 편이야?", ["guard", "scope", "clarify", "respond"]),
        (
            "지급은 어떻게 나갔어?",
            ["guard", "scope", "clarify", "interpret", "engine", "validate_result", "respond"],
        ),
    ],
)
def test_branch_paths(service: QueryService, question: str, trace: list[str]) -> None:
    ask(service, question)
    state = last_state(service)
    assert state["node_trace"] == trace
    assert set(state["node_ms"]) == set(trace)


def test_history_accumulates_per_session(service: QueryService) -> None:
    ask(service, "A 청구 건 기본 정보 좀 보여줘")
    ask(service, "이 지급 기록 지워줘")
    ask(service, "그래서 총 얼마 받은 거야")
    history = service.history("g1")
    assert [t["status"] for t in history] == ["ANSWER", "BLOCK", "ANSWER"]
    assert last_state(service)["turn"] == 3


def test_sessions_are_isolated(service: QueryService) -> None:
    ask(service, "지급은 어떻게 나갔어?", session_id="a")
    ask(service, "지급은 어떻게 나갔어?", session_id="a")
    ask(service, "지급은 어떻게 나갔어?", session_id="b")
    assert len(service.history("a")) == 2
    assert len(service.history("b")) == 1


def test_turn_fields_do_not_leak(service: QueryService) -> None:
    """ANSWER 다음의 BLOCK 턴에 이전 턴의 sql·표가 남으면 안 된다."""
    ask(service, "지급은 어떻게 나갔어?")
    resp = ask(service, "이 지급 기록 지워줘")
    state = last_state(service)
    assert resp.table is None
    assert state["sql"] is None and state["rows"] == []
    assert state["node_trace"] == ["guard", "respond"]


def test_new_turn_state_resets_every_turn_field() -> None:
    state = new_turn_state("s", "q", None, 1)
    assert "history" not in state
    assert "previous_ir" not in state  # 대화 단위라 턴마다 지우지 않는다
    assert set(LOG_FIELDS) <= set(state) | {"latency_ms"}


def test_audit_log_has_fields_and_no_answer(
    service: QueryService, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="query_service.audit"):
        resp = ask(service, "지급은 어떻게 나갔어?")
    record = json.loads(caplog.records[-1].getMessage())
    assert set(record) == set(LOG_FIELDS)
    assert record["request_id"] == resp.request_id
    assert record["status"] == "ANSWER"
    assert record["latency_ms"] >= 0
    assert resp.answer not in caplog.text  # 답변 본문은 로그에 남기지 않는다


def test_build_log_record_only_log_fields() -> None:
    record = build_log_record({"request_id": "r", "answer": "비밀", "rows": [[1]]})
    assert set(record) == set(LOG_FIELDS)
    assert "비밀" not in json.dumps(record, ensure_ascii=False)


def test_engine_can_be_swapped() -> None:
    """교체 지점: QueryEngine만 바꿔 끼워도 그래프·API는 그대로 동작해야 한다."""

    class FakeEngine:
        def run(self, ir, scope):
            return EngineResult(
                answer="실제 엔진 답", columns=["n"], rows=[[1], [2]], sql="SELECT n"
            )

    components = mock_components()
    components.engine = FakeEngine()
    resp = ask(QueryService(components), "지급은 어떻게 나갔어?")
    assert resp.answer == "실제 엔진 답"
    assert resp.evidence.row_count == 2
    assert resp.evidence.sql == "SELECT n"


def test_guard_can_be_swapped() -> None:
    class StrictGuard:
        def check(self, question, target, history):
            return Decision(hit=True, reason_code="BLOCK_TEST", message="테스트 차단")

    components = mock_components()
    components.guard = StrictGuard()
    resp = ask(QueryService(components), "지급은 어떻게 나갔어?")
    assert resp.status == "BLOCK"
    assert resp.reason_code == "BLOCK_TEST"


def test_same_session_requests_are_serialized() -> None:
    """같은 세션 요청이 동시에 들어와도 턴이 빠지거나 번호가 겹치지 않아야 한다."""
    import threading
    import time

    class SlowEngine:
        def run(self, ir, scope):
            time.sleep(0.01)  # 요청이 겹치도록 일부러 늦춘다
            return EngineResult(answer="ok", columns=["n"], rows=[[1]])

    components = mock_components()
    components.engine = SlowEngine()
    service = QueryService(components)
    threads = [
        threading.Thread(target=ask, args=(service, f"지급 내역 {i}번 보여줘", "same"))
        for i in range(10)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    history = service.history("same")
    assert len(history) == 10
    assert len({t["question"] for t in history}) == 10


@pytest.mark.parametrize(
    ("question", "hidden"),
    [
        ("A 연락처 010-1234-5678 맞는지 확인해줘", "010-1234-5678"),
        ("주민번호 900101-1234567 사고 보여줘", "900101-1234567"),
        ("a.b@example.com 으로 청구한 건", "a.b@example.com"),
        ("계좌 1234567890 지급 보여줘", "1234567890"),
        ("A 결제 4111-1111-1111-1111 지급 내역", "4111-1111-1111-1111"),
        ("카드 4111 1111 1111 1111 확인", "4111 1111 1111 1111"),
        ("계좌 110-123-456789 입금", "110-123-456789"),
    ],
)
def test_audit_log_masks_pii_in_question(question: str, hidden: str) -> None:
    record = build_log_record({"question": question, "reason_code": None})
    assert hidden not in record["question"]
    assert "[MASKED]" in record["question"]


def test_audit_log_keeps_dates() -> None:
    """날짜는 개인정보가 아니므로 가리지 않는다 (기간 질문 분석에 필요)."""
    record = build_log_record({"question": "2024-03-15 사고 보여줘", "reason_code": None})
    assert record["question"] == "2024-03-15 사고 보여줘"


def test_audit_log_redacts_pii_block(
    service: QueryService, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="query_service.audit"):
        ask(service, "홍길동 이름이랑 연락처 알려줘")
    record = json.loads(caplog.records[-1].getMessage())
    assert record["reason_code"] == "BLOCK_PII"
    assert record["question"] == "[REDACTED:BLOCK_PII]"
    assert "홍길동" not in caplog.text


def test_create_app_turns_on_audit_log(capsys: pytest.CaptureFixture) -> None:
    """기본 실행(설정 없이 create_app)에서도 감사 로그가 표준 출력으로 나와야 한다."""
    from fastapi.testclient import TestClient

    from query_service.api import create_app

    create_app(QueryService())
    client = TestClient(create_app(QueryService()))  # 두 번 불러도 핸들러가 중복되지 않아야 함
    audit = logging.getLogger("query_service.audit")
    assert audit.getEffectiveLevel() == logging.INFO
    assert sum(getattr(h, "_query_service_audit", False) for h in audit.handlers) == 1

    # 핸들러는 처음 만들 때의 stdout을 잡고 있으므로, 캡처된 stdout으로 바꿔 끼운다.
    import sys

    handler = next(h for h in audit.handlers if getattr(h, "_query_service_audit", False))
    handler.setStream(sys.stdout)
    capsys.readouterr()
    client.post("/query", json={"session_id": "log", "question": "지급은 어떻게 나갔어?"})
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(lines) == 1
    assert json.loads(lines[0])["status"] == "ANSWER"


# ---------------------------------------------------------------- interpret 노드·previous_ir
class RecordingInterpreter:
    """받은 previous_ir·feedback을 기록하고, 정해 둔 해석을 돌려준다 (없으면 RESOLVED)."""

    def __init__(self, *results: Interpretation) -> None:
        self.results = list(results)
        self.calls: list[dict] = []

    def interpret(
        self, question, target, history, previous_ir, feedback, attempted_ir=None,
        pending_clarification=None,
    ):
        self.calls.append({
            "previous_ir": previous_ir, "feedback": list(feedback), "attempted_ir": attempted_ir,
        })
        if self.results:
            return self.results.pop(0)
        ir = QueryIR(subject=target, metrics=["demo_count"], dimensions=[question[:2]])
        return Interpretation(status=InternalStatus.RESOLVED, query_ir=ir)


def test_previous_ir_is_kept_per_session_and_passed_next_turn() -> None:
    interp = RecordingInterpreter()
    components = mock_components()
    components.interpreter = interp
    service = QueryService(components)
    ask(service, "지급은 어떻게 나갔어?", session_id="p1")
    ask(service, "이 지급 기록 지워줘", session_id="p1")  # BLOCK: previous_ir는 그대로
    ask(service, "청구 건수 알려줘", session_id="p1")
    ask(service, "지급은 어떻게 나갔어?", session_id="p2")  # 다른 세션은 맥락 없음
    assert interp.calls[0]["previous_ir"] is None
    assert interp.calls[1]["previous_ir"].dimensions == ["지급"]
    assert interp.calls[2]["previous_ir"] is None
    assert last_state(service, "p1")["previous_ir"]["dimensions"] == ["청구"]


@pytest.mark.parametrize("status", ["CLARIFY", "BLOCK", "ABSTAIN"])
def test_interpreter_stop_status_goes_to_respond(status: str) -> None:
    stop = Interpretation(status=status, reason_code=f"{status}_SEMANTIC", message="해석 판단")
    components = mock_components()
    components.interpreter = RecordingInterpreter(stop)
    service = QueryService(components)
    resp = ask(service, "지급은 어떻게 나갔어?", session_id="stop")
    assert resp.status == status
    assert resp.reason_code == f"{status}_SEMANTIC"
    assert resp.table is None
    assert last_state(service, "stop")["node_trace"][-2:] == ["interpret", "respond"]


def test_interpretation_rejects_bad_combinations() -> None:
    with pytest.raises(ValueError):
        Interpretation(status=InternalStatus.RESOLVED)  # IR 없음
    with pytest.raises(ValueError):
        Interpretation(status="ANSWER")  # 해석 단계에서 쓸 수 없는 상태
    with pytest.raises(ValueError):
        Interpretation(status="CLARIFY", query_ir=QueryIR(subject="A"))


def test_unresolvable_target_scope_blocks_before_engine() -> None:
    class NoScope:
        def resolve(self, target):
            return None

    components = mock_components()
    components.target_scope = NoScope()
    resp = ask(QueryService(components), "지급은 어떻게 나갔어?")
    assert resp.status == "BLOCK"
    assert resp.reason_code == "BLOCK_SCOPE_VIOLATION"


def test_semantic_retry_distinguishes_last_answer_from_last_attempt() -> None:
    previous = QueryIR(subject="A", metrics=["claim_count"])
    failed = QueryIR(subject="A", metrics=["unknown"])
    fixed = QueryIR(subject="A", metrics=["accident_count"])
    interpreter = RecordingInterpreter(
        Interpretation(status="RESOLVED", query_ir=previous),
        Interpretation(status="RETRY", attempted_ir=failed, message="지표 ID 확인"),
        Interpretation(status="RETRY", message="출력 형식 확인"),
        Interpretation(status="RESOLVED", query_ir=fixed),
    )
    components = mock_components()
    components.interpreter = interpreter
    service = QueryService(components)
    ask(service, "지급은 어떻게 나갔어?", session_id="r")
    response = ask(service, "청구 건수 알려줘", session_id="r")
    assert response.status == "ANSWER" and response.evidence.query_ir == fixed.model_dump()
    assert [c["attempted_ir"] for c in interpreter.calls] == [None, None, failed, None]
    assert [c["previous_ir"] for c in interpreter.calls] == [None, previous, previous, previous]
    assert interpreter.calls[-1]["feedback"] == ["지표 ID 확인", "출력 형식 확인"]
    assert last_state(service, "r")["node_trace"].count("engine") == 1


def test_repeated_semantic_failure_exhausts_budget_without_engine() -> None:
    fail = Interpretation(status="RETRY", message="해석 형식 확인")
    components = mock_components()
    components.interpreter = RecordingInterpreter(fail, fail, fail)
    service = QueryService(components)
    response = ask(service, "청구 건수 알려줘", session_id="invalid")
    state = last_state(service, "invalid")
    assert response.status == "ABSTAIN" and response.reason_code == "ABSTAIN_SEMANTIC"
    assert state["node_trace"].count("interpret") == 3 and "engine" not in state["node_trace"]
    assert state["failure"] is None and state["attempted_ir"] is None and not state["feedback"]
    assert response.evidence.query_ir is None


def test_reinterpretation_stop_discards_failed_execution() -> None:
    from query_service.ports import EngineResult

    class FailedEngine:
        def run(self, ir, scope):
            return EngineResult(answer="실패한 답변", columns=["연락처"], rows=[["합성"]],
                                scope={"이전 시도": "제외"}, sql="SELECT")

    ir = QueryIR(subject="A", metrics=["claim_count"])
    interpreter = RecordingInterpreter(
        Interpretation(status="RESOLVED", query_ir=ir),
        Interpretation(status="CLARIFY", message="조회 기간은?"),
    )
    components = mock_components()
    components.interpreter = interpreter
    components.engine = FailedEngine()
    service = QueryService(components)
    response = ask(service, "청구 건수 알려줘", session_id="failed")
    assert interpreter.calls[-1]["attempted_ir"] == ir
    assert response.status == "CLARIFY" and response.answer == "" and response.table is None
    assert response.evidence.row_count is None and response.evidence.query_ir is None
    assert response.evidence.validation == [] and response.evidence.scope == {}
    assert response.evidence.sql is None and service.history("failed")[-1]["query_ir"] is None
