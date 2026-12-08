"""결과 검증 노드(validate_result)와 재해석(retry) 최대 2회 제한 테스트."""

from __future__ import annotations

import pytest

from query_service import config
from query_service.contracts import EmptyReason, QueryRequest
from query_service.mocks import MockInterpreter, RuleResultValidator, mock_components
from query_service.ports import EngineResult, EngineStatus
from query_service.service import QueryService

QUESTION = "지급은 어떻게 나갔어?"  # guard·scope·clarify를 모두 통과해 engine까지 가는 질문
GOOD = EngineResult(answer="지급 3회", columns=["월", "금액"], rows=[["201901", 100]], sql="SELECT")
# 결과 0건인데 원인(empty_reason)이 없다 → 결과 검증 실패
BAD = EngineResult(answer="0건", columns=["월", "금액"], rows=[], sql="SELECT")


class RecordingInterpreter(MockInterpreter):
    """mock 해석을 그대로 쓰면서, 시도마다 받은 feedback(이전 실패 사유)을 기록한다."""

    def __init__(self) -> None:
        self.feedbacks: list[list[str]] = []

    def interpret(
        self, question, target, history, previous_ir, feedback, attempted_ir=None,
        pending_clarification=None,
    ):
        self.feedbacks.append(list(feedback))
        return super().interpret(question, target, history, previous_ir, feedback)


class ScriptedEngine:
    """정해 둔 결과를 차례로 돌려준다. 재해석은 interpret 노드에서 하므로 feedback은
    같이 붙인 RecordingInterpreter(self.interpreter)가 기록한다."""

    def __init__(self, *results: EngineResult) -> None:
        self.results = list(results)
        self.interpreter = RecordingInterpreter()
        self.calls = 0

    @property
    def feedbacks(self) -> list[list[str]]:
        return self.interpreter.feedbacks

    def run(self, ir, scope):
        self.calls += 1
        return self.results[min(self.calls - 1, len(self.results) - 1)]


def make_service(engine: ScriptedEngine, **kwargs) -> QueryService:
    components = mock_components()
    components.engine = engine
    components.interpreter = engine.interpreter
    return QueryService(components, **kwargs)


def ask(service: QueryService, session_id: str = "v1"):
    resp = service.ask(QueryRequest(session_id=session_id, question=QUESTION, target="A"))
    state = service.graph.get_state({"configurable": {"thread_id": session_id}}).values
    return resp, state


def test_retry_limit_constant_is_two() -> None:
    assert config.MAX_REINTERPRET_RETRIES == 2  # 처음 1번 + 재시도 2번 = 최대 3번


def test_validation_fail_then_retry_succeeds() -> None:
    engine = ScriptedEngine(BAD, GOOD)
    resp, state = ask(make_service(engine))
    assert resp.status == "ANSWER"
    assert resp.table is not None
    assert state["retry_count"] == 1
    assert state["retry_reasons"] == ["RESULT_EMPTY_REASON_MISSING"]
    # 두 번째 시도에는 첫 번째 실패 사유가 feedback으로 넘어간다
    assert engine.feedbacks == [[], ["RESULT_EMPTY_REASON_MISSING"]]
    assert state["node_trace"] == [
        "guard", "scope", "clarify",
        "interpret", "engine", "validate_result", "retry",
        "interpret", "engine", "validate_result", "respond",
    ]  # fmt: skip


def test_three_validation_failures_end_in_abstain() -> None:
    engine = ScriptedEngine(BAD)
    resp, state = ask(make_service(engine))
    assert len(engine.feedbacks) == 3  # 처음 + 재시도 2번
    assert resp.status == "ABSTAIN"
    assert resp.reason_code == "ABSTAIN_RESULT_INVALID"
    assert "3번" in resp.message
    assert resp.table is None and resp.answer == ""
    assert resp.evidence.sql is None  # 확정 못 한 조회문은 응답에 넣지 않는다
    assert state["retry_count"] == 2
    assert state["retry_reasons"] == ["RESULT_EMPTY_REASON_MISSING"] * 3
    assert state["node_trace"].count("engine") == 3
    assert state["node_trace"].count("interpret") == 3  # retry는 interpret로 돌아간다
    assert state["node_trace"][-2:] == ["retry", "respond"]


def test_precheck_retry_from_engine_ends_in_precheck_abstain() -> None:
    """실행 전 검사는 엔진 책임: 엔진이 RETRY면 재해석, 한도를 넘으면 ABSTAIN_PRECHECK_FAILED."""
    fail = EngineResult(status=EngineStatus.RETRY, reason_code="PRECHECK_FORBIDDEN_COLUMN")
    engine = ScriptedEngine(fail)
    resp, state = ask(make_service(engine))
    assert len(engine.feedbacks) == 3
    assert resp.status == "ABSTAIN"
    assert resp.reason_code == "ABSTAIN_PRECHECK_FAILED"
    assert "validate_result" not in state["node_trace"]  # 실행 전 검사 실패라 검증까지 안 간다


def test_precheck_retry_then_success() -> None:
    fail = EngineResult(status=EngineStatus.RETRY, reason_code="PRECHECK_DANGEROUS_SQL")
    engine = ScriptedEngine(fail, GOOD)
    resp, state = ask(make_service(engine))
    assert resp.status == "ANSWER"
    assert state["retry_reasons"] == ["PRECHECK_DANGEROUS_SQL"]


@pytest.mark.parametrize("status", ["BLOCK", "ABSTAIN", "CLARIFY"])
def test_engine_block_or_abstain_is_followed_as_is(status: str) -> None:
    result = EngineResult(
        status=EngineStatus(status), reason_code=f"{status}_TEST", message="엔진 판단"
    )
    engine = ScriptedEngine(result)
    resp, state = ask(make_service(engine))
    assert resp.status == status
    assert resp.reason_code == f"{status}_TEST"
    assert engine.calls == 1  # 재시도하지 않는다
    assert state["node_trace"][-2:] == ["engine", "respond"]


def test_validation_off_passes_through() -> None:
    engine = ScriptedEngine(BAD)
    resp, state = ask(make_service(engine, enable_result_validation=False))
    assert resp.status == "ANSWER"
    assert len(engine.feedbacks) == 1
    assert "validate_result" in state["node_trace"]
    assert {"check": "결과 검증", "result": "꺼짐"} in state["validation"]


def test_max_retries_can_be_changed() -> None:
    engine = ScriptedEngine(BAD)
    resp, _ = ask(make_service(engine, max_retries=0))
    assert resp.status == "ABSTAIN"
    assert len(engine.feedbacks) == 1


def test_retry_fields_reset_every_turn() -> None:
    engine = ScriptedEngine(BAD, GOOD)
    service = make_service(engine)
    ask(service, "same")
    _, state = ask(service, "same")
    assert state["retry_count"] == 0 and state["retry_reasons"] == []


# ---------------------------------------------------------------- RuleResultValidator 규칙
def _validate(result: EngineResult, **kwargs):
    return RuleResultValidator(**kwargs).validate(result, QUESTION, "A")


def test_validator_passes_good_result() -> None:
    outcome = _validate(GOOD)
    assert outcome.ok
    assert {"check": "세부 합계 = 전체 합계", "result": "해당 없음"} in outcome.checks


def test_validator_accepts_zero_rows_with_reason() -> None:
    zero = EngineResult(columns=["월"], rows=[], empty_reason=EmptyReason.NO_MATCH)
    assert _validate(zero).ok


@pytest.mark.parametrize(
    ("result", "kwargs", "code"),
    [
        (EngineResult(columns=["a", "b"], rows=[[1]]), {}, "RESULT_SHAPE_MISMATCH"),
        (EngineResult(columns=["a"], rows=[]), {}, "RESULT_EMPTY_REASON_MISSING"),
        (EngineResult(columns=["연락처"], rows=[["x"]]), {}, "RESULT_FORBIDDEN_COLUMN"),
        (
            EngineResult(columns=["월", "비밀"], rows=[[1, 2]]),
            {"allowed_columns": frozenset({"월"})},
            "RESULT_FORBIDDEN_COLUMN",
        ),
        (
            EngineResult(
                columns=["월", "금액"],
                rows=[["201901", 100], ["201902", 50]],
                total=200,
                total_column="금액",
            ),
            {},
            "RESULT_TOTAL_MISMATCH",
        ),
    ],
)
def test_validator_failures(result: EngineResult, kwargs: dict, code: str) -> None:
    outcome = _validate(result, **kwargs)
    assert not outcome.ok
    assert outcome.failure_code == code


def test_validator_total_matches() -> None:
    result = EngineResult(
        columns=["월", "금액"],
        rows=[["201901", 100], ["201902", 50]],
        total=150,
        total_column="금액",
    )
    assert _validate(result).ok


def test_validator_skips_total_check_when_truncated() -> None:
    # 잘린 결과는 일부 행만 있어 합계가 안 맞는 게 당연하다 → 실패가 아니라 건너뜀
    result = EngineResult(
        columns=["월", "금액"],
        rows=[["201901", 100]],
        total=150,
        total_column="금액",
        truncated=True,
    )
    outcome = _validate(result)
    assert outcome.ok
    assert {"check": "세부 합계 = 전체 합계", "result": "해당 없음"} in outcome.checks
    assert {"check": "행 수 상한 (잘림 여부)", "result": "잘림: 앞부분만 표시"} in outcome.checks


def test_validation_flag_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    monkeypatch.setenv("QUERY_SERVICE_ENABLE_RESULT_VALIDATION", "false")
    try:
        assert importlib.reload(config).ENABLE_RESULT_VALIDATION is False
        engine = ScriptedEngine(BAD)
        resp, _ = ask(make_service(engine))  # 인자를 안 주면 config 값을 쓴다
        assert resp.status == "ANSWER"
    finally:
        monkeypatch.delenv("QUERY_SERVICE_ENABLE_RESULT_VALIDATION")
        importlib.reload(config)
    assert config.ENABLE_RESULT_VALIDATION is True


# ---------------------------------------------------------------- 한도 초과 시 감사 로그 (#47)
def _audit_record(service: QueryService, caplog: pytest.LogCaptureFixture, session_id: str):
    import json
    import logging

    with caplog.at_level(logging.INFO, logger="query_service.audit"):
        resp, state = ask(service, session_id)
    return resp, state, json.loads(caplog.records[-1].getMessage())


def test_exhausted_turn_logs_last_ir_and_sql(caplog: pytest.LogCaptureFixture) -> None:
    """한도 초과로 끝나도 감사 로그에는 마지막 시도의 IR과 SQL이 남는다."""
    engine = ScriptedEngine(BAD)
    resp, state, record = _audit_record(make_service(engine), caplog, "log47")
    assert resp.status == "ABSTAIN" and resp.reason_code == "ABSTAIN_RESULT_INVALID"
    # 응답 evidence에는 지금처럼 확정 못 한 IR·SQL을 내보내지 않는다
    assert resp.evidence.sql is None and resp.evidence.query_ir is None
    last = record["last_attempt"]
    assert last["stage"] == "validation"
    assert last["sql"] == "SELECT"
    assert last["query_ir"]["metrics"]  # 마지막으로 시도한 Query IR
    assert record["query_ir"] is None and record["sql"] is None  # 확정 결과 칸은 그대로 비움


def test_exhausted_precheck_logs_last_attempt(caplog: pytest.LogCaptureFixture) -> None:
    fail = EngineResult(
        status=EngineStatus.RETRY, reason_code="PRECHECK_FORBIDDEN_COLUMN", sql="SELECT x"
    )
    _, _, record = _audit_record(make_service(ScriptedEngine(fail)), caplog, "log47p")
    assert record["last_attempt"]["stage"] == "precheck"
    assert record["last_attempt"]["sql"] == "SELECT x"
    assert record["last_attempt"]["query_ir"] is not None


def test_semantic_exhaustion_without_ir_logs_none(caplog: pytest.LogCaptureFixture) -> None:
    """IR을 만들기 전에 실패한 경우(시맨틱 실패)도 로그가 깨지지 않는다."""
    from query_service.ports import Interpretation

    class FailingInterpreter(MockInterpreter):
        def interpret(self, *args, **kwargs):
            return Interpretation(status="RETRY", message="해석 형식 확인")

    components = mock_components()
    components.interpreter = FailingInterpreter()
    resp, _, record = _audit_record(QueryService(components), caplog, "log47s")
    assert resp.reason_code == "ABSTAIN_SEMANTIC"
    assert record["last_attempt"] == {"stage": "semantic", "query_ir": None, "sql": None}


def test_last_attempt_is_cleared_on_next_turn(caplog: pytest.LogCaptureFixture) -> None:
    engine = ScriptedEngine(BAD, BAD, BAD, GOOD)
    service = make_service(engine)
    _audit_record(service, caplog, "log47n")
    resp, _, record = _audit_record(service, caplog, "log47n")
    assert resp.status == "ANSWER"
    assert record["last_attempt"] is None
