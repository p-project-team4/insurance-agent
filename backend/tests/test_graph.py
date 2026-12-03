"""그래프 분기 경로, 세션 맥락, 로그 필드, 모듈 교체 지점 테스트."""

from __future__ import annotations

import json
import logging

import pytest

from query_service.contracts import QueryRequest
from query_service.graph import new_turn_state
from query_service.graph.state import LOG_FIELDS
from query_service.mocks import mock_components
from query_service.ports import Decision, EngineResult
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
            ["guard", "scope", "clarify", "engine", "validate_result", "respond"],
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
        def run(self, question, target, history, feedback):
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
        def run(self, question, target, history, feedback):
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
