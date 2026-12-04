"""LLM Judge 모듈 테스트. Claude 대신 가짜 client와 가짜 judge 함수를 넣는다."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import get_args
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from semantic_layer.models import Period, QueryIR

from query_service.contracts import ReasonCode
from query_service.judge import (
    ErrorType,
    JudgeRequest,
    JudgeService,
    JudgeVerdict,
    claude_judge,
    decide,
)

IR = QueryIR(
    subject="A",
    role="insured",
    metrics=["demo_count"],
    period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
)
PREVIOUS_IR = QueryIR(subject="A", metrics=["demo_count"])
QUESTION = "A가 피보험자로 2019년에 낸 사고 몇 건이야?"
ERROR_TYPES = get_args(ErrorType)


def verdict(**kwargs) -> JudgeVerdict:
    return JudgeVerdict(**{"verdict": "PASS", "reason": "질문과 같습니다.", **kwargs})


def fake_client(stop_reason: str = "end_turn", parsed: JudgeVerdict | None = None) -> Mock:
    client = Mock()
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason=stop_reason, parsed_output=parsed if parsed is not None else verdict()
    )
    return client


# ---------------------------------------------------------------- 판정 형식 규칙


@pytest.mark.parametrize(
    "fields",
    [
        {"verdict": "PASS", "error_types": ["FILTER_MISSING"]},  # PASS인데 오류가 있음
        {"verdict": "RETRY"},  # RETRY인데 오류 종류가 없음
        {"verdict": "CLARIFY", "clarify_options": ["사고월 기준"]},  # 선택지 1개
        {"verdict": "PASS", "clarify_options": ["가", "나"]},  # CLARIFY가 아닌데 선택지
        {"verdict": "RETRY", "error_types": ["UNKNOWN_ERROR"]},  # 없는 오류 종류
        {"verdict": "PASS", "reason": ""},  # 이유가 빔
    ],
)
def test_inconsistent_verdict_is_rejected(fields: dict) -> None:
    with pytest.raises(ValidationError):
        verdict(**fields)


def test_request_cannot_carry_result_data() -> None:
    """실행 결과(행)를 넣을 필드가 없어서 데이터가 Claude로 나갈 수 없다."""
    with pytest.raises(ValidationError):
        JudgeRequest(question=QUESTION, query_ir=IR, rows=[[1, 2]])


# ---------------------------------------------------------------- 판정 → 그래프 결과


def test_pass() -> None:
    d = decide(verdict())
    assert d.action == "PASS"
    assert d.reason_code is None and d.failure_code is None


@pytest.mark.parametrize("error_type", ERROR_TYPES)
def test_retry_uses_error_type_as_failure_code(error_type: str) -> None:
    d = decide(verdict(verdict="RETRY", error_types=[error_type], reason="기준이 다릅니다."))
    assert d.action == "RETRY"
    assert d.failure_code == f"JUDGE_{error_type}"
    assert d.reason_code is None  # 응답 코드는 재해석 한도를 넘었을 때 그래프가 붙인다
    assert d.message == "기준이 다릅니다."


def test_retry_keeps_all_error_types() -> None:
    d = decide(
        verdict(
            verdict="RETRY",
            error_types=["TIME_BASIS_CONFUSION", "FILTER_MISSING"],
            reason="지급월로 잡았고 역할 조건이 빠졌습니다.",
        )
    )
    assert d.failure_code == "JUDGE_TIME_BASIS_CONFUSION"
    assert d.error_types == ("TIME_BASIS_CONFUSION", "FILTER_MISSING")


def test_clarify() -> None:
    options = ["사고가 난 달 기준", "보험금을 받은 달 기준"]
    d = decide(
        verdict(verdict="CLARIFY", reason="어느 달 기준으로 볼까요?", clarify_options=options)
    )
    assert d.action == "CLARIFY"
    assert d.reason_code == ReasonCode.CLARIFY_AMBIGUOUS_IR.value
    assert d.clarify_options == tuple(options)
    assert d.message == "어느 달 기준으로 볼까요?"


def test_failed_judge_does_not_pass() -> None:
    d = decide(None)
    assert d.action == "ABSTAIN"
    assert d.reason_code == ReasonCode.ABSTAIN_JUDGE_FAILED.value


# ---------------------------------------------------------------- Claude 호출


def test_claude_call() -> None:
    client = fake_client()
    judge = claude_judge("test-model", client=client)
    request = JudgeRequest(question=QUESTION, query_ir=IR, previous_ir=PREVIOUS_IR)

    assert judge(request) == verdict()

    args = client.messages.parse.call_args.kwargs
    assert args["model"] == "test-model"
    assert args["output_format"] is JudgeVerdict
    # system: 지침 + 오류 종류 + 합성 카탈로그. 질문은 넣지 않는다 (질문은 지시가 아니라 데이터).
    assert "<CATALOG>" in args["system"] and "demo_count" in args["system"]
    assert all(error_type in args["system"] for error_type in ERROR_TYPES)
    assert QUESTION not in args["system"]
    # user: 질문, IR, 이전 IR만 JSON으로 보낸다.
    [message] = args["messages"]
    assert message["role"] == "user"
    assert set(json.loads(message["content"])) == {"question", "query_ir", "previous_ir"}


@pytest.mark.parametrize(
    ("stop_reason", "parsed"),
    [("max_tokens", verdict()), ("refusal", verdict()), ("end_turn", None)],
)
def test_incomplete_response_is_failure(stop_reason: str, parsed: JudgeVerdict | None) -> None:
    client = Mock()
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason=stop_reason, parsed_output=parsed
    )
    judge = claude_judge("test-model", client=client)
    assert judge(JudgeRequest(question=QUESTION, query_ir=IR)) is None


def test_off_format_response_is_failure() -> None:
    """응답이 판정 규칙에 어긋나면(예: PASS인데 오류 종류가 있음) 판정 실패다."""
    try:
        verdict(error_types=["FILTER_MISSING"])
    except ValidationError as e:
        error = e
    client = Mock()
    client.messages.parse.side_effect = error
    judge = claude_judge("test-model", client=client)
    assert judge(JudgeRequest(question=QUESTION, query_ir=IR)) is None


def test_api_error_is_raised() -> None:
    """API 연결 오류는 판정 실패로 숨기지 않고 예외로 올린다 (API가 ERROR로 바꾼다)."""
    client = Mock()
    client.messages.parse.side_effect = RuntimeError("connection reset")
    judge = claude_judge("test-model", client=client)
    with pytest.raises(RuntimeError):
        judge(JudgeRequest(question=QUESTION, query_ir=IR))


# ---------------------------------------------------------------- 그래프 입구


def test_service_check_builds_request_and_decides() -> None:
    seen: list[JudgeRequest] = []

    def fake_judge(request: JudgeRequest) -> JudgeVerdict:
        seen.append(request)
        return verdict(verdict="RETRY", error_types=["METRIC_CONFUSION"], reason="지표가 다릅니다.")

    d = JudgeService(fake_judge).check(QUESTION, IR, PREVIOUS_IR)

    assert d.action == "RETRY" and d.failure_code == "JUDGE_METRIC_CONFUSION"
    assert seen == [JudgeRequest(question=QUESTION, query_ir=IR, previous_ir=PREVIOUS_IR)]
