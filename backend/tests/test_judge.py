"""LLM Judge 모듈 테스트. Claude 대신 가짜 client와 가짜 judge 함수를 넣는다."""

from __future__ import annotations

import json
from shutil import copytree
from types import SimpleNamespace
from typing import get_args
from unittest.mock import Mock

import pytest
from insurance_common import Period, QueryIR
from pydantic import ValidationError
from semantic_layer.service import BUNDLED_CATALOG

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
    metrics=["accident_count"],
    period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
)
PREVIOUS_IR = QueryIR(subject="A", metrics=["accident_count"])
QUESTION = "A가 피보험자로 2019년에 낸 사고 몇 건이야?"
ERROR_TYPES = get_args(ErrorType)


def verdict(**kwargs) -> JudgeVerdict:
    return JudgeVerdict(**{"verdict": "PASS", "reason": "질문과 같습니다.", **kwargs})


def response(stop_reason: str = "end_turn", text: str | None = None) -> SimpleNamespace:
    """messages.create 응답 모양. text가 None이면 정상 PASS 판정 JSON을 넣는다."""
    body = verdict().model_dump_json() if text is None else text
    return SimpleNamespace(
        stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=body)]
    )


def fake_client(resp: SimpleNamespace | None = None) -> Mock:
    client = Mock()
    client.messages.create.return_value = resp if resp is not None else response()
    return client


def make_judge(client: Mock, **kwargs):
    return claude_judge("test-model", mock_data_only=True, client=client, **kwargs)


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
    request = JudgeRequest(question=QUESTION, query_ir=IR, previous_ir=PREVIOUS_IR)

    assert make_judge(client)(request) == verdict()

    args = client.messages.create.call_args.kwargs
    assert args["model"] == "test-model"
    assert args["output_config"]["format"]["type"] == "json_schema"
    schema = args["output_config"]["format"]["schema"]
    assert set(schema["properties"]) == {"verdict", "error_types", "reason", "clarify_options"}
    assert set(schema["required"]) == {"verdict", "reason"}
    assert schema["additionalProperties"] is False
    assert '"anyOf"' not in json.dumps(schema) and '"$defs"' not in schema
    # system: 지침 + 오류 종류 + 해석기와 같은 보험 카탈로그. 질문은 넣지 않는다.
    assert "<CATALOG>" in args["system"] and "accident_count" in args["system"]
    assert all(error_type in args["system"] for error_type in ERROR_TYPES)
    assert QUESTION not in args["system"]
    # user: 질문, IR, 이전 IR만 보낸다. 조사 대상 ID(subject)는 빠진다.
    [message] = args["messages"]
    assert message["role"] == "user"
    payload = json.loads(message["content"])
    assert set(payload) == {"question", "query_ir", "previous_ir"}
    assert "subject" not in payload["query_ir"] and "subject" not in payload["previous_ir"]
    assert payload["query_ir"]["period"]["date_type"] == "accident_month"


def test_demo_catalog_can_be_selected() -> None:
    client = fake_client()
    make_judge(client, catalog_dir=BUNDLED_CATALOG)(JudgeRequest(question=QUESTION, query_ir=IR))
    assert "demo_count" in client.messages.create.call_args.kwargs["system"]


def test_claude_needs_mock_data_only() -> None:
    """팀 규칙: Claude는 모의 데이터 전용 환경에서만 쓴다."""
    client = fake_client()
    with pytest.raises(ValueError, match="모의 데이터"):
        claude_judge("test-model", client=client)
    client.messages.create.assert_not_called()


def test_unbundled_catalog_is_rejected(tmp_path) -> None:
    copied = copytree(BUNDLED_CATALOG, tmp_path / "catalog")
    client = fake_client()
    with pytest.raises(ValueError, match="번들 카탈로그"):
        make_judge(client, catalog_dir=copied)
    client.messages.create.assert_not_called()


@pytest.mark.parametrize(
    "resp",
    [
        response(stop_reason="max_tokens"),  # 잘림
        response(stop_reason="refusal"),  # 거절
        SimpleNamespace(stop_reason="end_turn", content=[]),  # 텍스트 없음
    ],
)
def test_incomplete_response_is_failure(resp: SimpleNamespace) -> None:
    judge = make_judge(fake_client(resp))
    assert judge(JudgeRequest(question=QUESTION, query_ir=IR)) is None


@pytest.mark.parametrize(
    "text",
    [
        "판정 결과가 아닌 문장",  # JSON이 아님
        json.dumps({"verdict": "PASS", "error_types": ["FILTER_MISSING"], "reason": "x"}),
    ],
)
def test_off_format_response_is_failure(text: str) -> None:
    """JSON이 아니거나 판정 규칙에 어긋나면(PASS인데 오류 종류가 있음) 판정 실패다."""
    judge = make_judge(fake_client(response(text=text)))
    assert judge(JudgeRequest(question=QUESTION, query_ir=IR)) is None


def test_api_error_is_raised() -> None:
    """API 연결 오류는 판정 실패로 숨기지 않고 예외로 올린다 (API가 ERROR로 바꾼다)."""
    client = Mock()
    client.messages.create.side_effect = RuntimeError("connection reset")
    with pytest.raises(RuntimeError):
        make_judge(client)(JudgeRequest(question=QUESTION, query_ir=IR))


# ---------------------------------------------------------------- 그래프 입구


def test_service_check_builds_request_and_decides() -> None:
    seen: list[JudgeRequest] = []

    def fake_judge(request: JudgeRequest) -> JudgeVerdict:
        seen.append(request)
        return verdict(verdict="RETRY", error_types=["METRIC_CONFUSION"], reason="지표가 다릅니다.")

    d = JudgeService(fake_judge).check(QUESTION, IR, PREVIOUS_IR)

    assert d.action == "RETRY" and d.failure_code == "JUDGE_METRIC_CONFUSION"
    assert seen == [JudgeRequest(question=QUESTION, query_ir=IR, previous_ir=PREVIOUS_IR)]
