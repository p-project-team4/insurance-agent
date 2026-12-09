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
from query_service.judge.decision import NO_PERIOD, stated_period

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
    assert '"anyOf"' not in json.dumps(schema) and "$defs" not in schema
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
    client = fake_client(response(text=text))
    assert make_judge(client)(JudgeRequest(question=QUESTION, query_ir=IR)) is None
    assert client.messages.create.call_count == 2  # 한 번 더 불러 보고 그래도 다르면 실패


def test_off_format_response_is_retried_once() -> None:
    """형식 규칙에 어긋난 응답 뒤에 맞는 응답이 오면 그 판정을 쓴다."""
    bad = json.dumps({"verdict": "RETRY", "error_types": [], "reason": "다릅니다."})
    client = Mock()
    client.messages.create.side_effect = [response(text=bad), response()]
    result = make_judge(client)(JudgeRequest(question=QUESTION, query_ir=IR))
    assert result is not None and result.verdict == "PASS"
    assert client.messages.create.call_count == 2


def test_incomplete_response_is_not_retried() -> None:
    client = fake_client(response(stop_reason="max_tokens"))
    assert make_judge(client)(JudgeRequest(question=QUESTION, query_ir=IR)) is None
    assert client.messages.create.call_count == 1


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


# ---------------------------------------------------------------- 코드 규칙 (#72)

A09 = "2018년 9월 보험금 청구는 몇 건이야?"


def claim_ir(
    date_type: str = "accident_month",
    metrics=("claim_count",),
    month: str = "2018-09",
    group_by=(),
) -> QueryIR:
    return QueryIR(
        subject="A",
        metrics=list(metrics),
        period=Period(start=month, end=month, date_type=date_type),
        group_by=list(group_by),
    )


def time_basis_retry(request: JudgeRequest) -> JudgeVerdict:
    return verdict(
        verdict="RETRY", error_types=["TIME_BASIS_CONFUSION"], reason="질문은 청구 접수월입니다."
    )


def passing(request: JudgeRequest) -> JudgeVerdict:
    return verdict()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2018년 9월 보험금 청구는 몇 건이야?", ("2018-09", "2018-09")),
        ("2019년 사고는 몇 건이야?", ("2019-01", "2019-12")),
        ("2018년 7월부터 2020년 6월까지 사고 건수", ("2018-07", "2020-06")),
        ("2018년 7월부터 12월까지 청구", ("2018-07", "2018-12")),
        ("그럼 같은 조건으로 사고는 몇 건이야?", NO_PERIOD),
        ("작년 사고는 몇 건이야?", None),  # 상대 표현은 읽지 않는다
        ("2020년 1분기 보험금 청구 건수는?", None),
        ("2018년이랑 2019년 사고", None),  # 연도가 둘
        ("9월 청구 건수", None),  # 연도가 없다
        ("2018년 13월 사고", None),
        ("2018년 7월부터 13월까지 사고", None),
        ("2018년 7월부터 12월 사고", None),  # "까지"가 없다
        ("대상자 9000502의 2019년 사고는 몇 건이야?", None),  # 숫자가 남으면 확인하지 못한 것
    ],
)
def test_stated_period(text: str, expected) -> None:
    assert stated_period(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # 읽은 기간을 좁히거나 바꾸는 말이 뒤따른다 (#84 리뷰)
        "2018년 7월부터 12월까지 중 최근 3개월 보험금 청구 건수는?",
        "2018년 7월부터 12월까지 중 마지막 달 보험금 청구 건수는?",
        "2018년 마지막 3개월 보험금 청구 건수는?",
        "2018년 말 보험금 청구 건수는?",
        "2018년 9월 초 보험금 청구 건수는?",
        "2018년 9월 15일 보험금 청구 건수는?",
        "2018년 9월 첫 주 보험금 청구 건수는?",
        "2018년 9월 말고 보험금 청구 건수는?",
        "2018년 9월 제외한 보험금 청구 건수는?",
    ],
)
def test_period_with_a_modifier_is_not_read(text: str) -> None:
    assert stated_period(text) is None


@pytest.mark.parametrize(
    "text",
    [
        # 읽지 못하는 표기를 "기간 없음"으로 보지 않는다 (#84 리뷰)
        "2018-10 보험금 청구는 몇 건이야?",
        "2018.10 보험금 청구는 몇 건이야?",
        "2018/10 보험금 청구는 몇 건이야?",
        "201810 보험금 청구는 몇 건이야?",
        "18년 보험금 청구는 몇 건이야?",
        "1년간 보험금 청구는 몇 건이야?",
        "3개월간 보험금 청구는 몇 건이야?",
        "한 달간 보험금 청구는 몇 건이야?",
        "어제 보험금 청구는 몇 건이야?",
        "전월 보험금 청구는 몇 건이야?",
        "연초 보험금 청구는 몇 건이야?",
    ],
)
def test_unsupported_date_notation_is_not_no_period(text: str) -> None:
    assert stated_period(text) is None


def test_modified_range_is_not_overridden() -> None:
    """범위 뒤에 "최근 3개월"이 붙었는데 해석기가 범위 전체를 냈다. Judge의 RETRY를 그대로 둔다."""
    question = "2018년 7월부터 12월까지 중 최근 3개월 보험금 청구 건수는?"
    whole_range = claim_ir().model_copy(
        update={"period": Period(start="2018-07", end="2018-12", date_type="accident_month")}
    )
    d = JudgeService(time_basis_retry).check(question, whole_range)
    assert d.action == "RETRY" and d.override is None

    plain = "2018년 7월부터 12월까지 보험금 청구 건수는?"  # 수식어가 없는 범위는 계속 바꾼다
    assert JudgeService(time_basis_retry).check(plain, whole_range).action == "PASS"


def test_unsupported_notation_does_not_inherit_previous_period() -> None:
    """질문은 2018-10인데 해석기가 이전 턴의 2018-09를 이어받았다. 이어받았다고 보지 않는다."""
    question = "2018-10 보험금 청구는 몇 건이야?"
    d = JudgeService(time_basis_retry).check(question, claim_ir(), claim_ir())
    assert d.action == "RETRY" and d.override is None


def test_single_time_basis_retry_becomes_pass_with_notice() -> None:
    """청구 건수는 사고발생월 기준만 있어서 재해석해도 바꿀 수 없다 → PASS + 안내 문구."""
    d = JudgeService(time_basis_retry).check(A09, claim_ir())

    assert d.action == "PASS"
    assert d.override == "SINGLE_TIME_BASIS"
    assert d.error_types == ("TIME_BASIS_CONFUSION",)  # Judge가 원래 문제 삼은 것은 남긴다
    assert d.applied_rules == (
        "보험금 청구 건수는 사고발생월 기준으로만 집계할 수 있어 사고발생월 기준으로 조회했습니다.",
    )


def test_wrong_period_value_is_not_overridden() -> None:
    """달이 틀린 해석도 Judge는 TIME_BASIS_CONFUSION으로 분류한다. 기간 값이 질문과 다르면
    바꾸지 않는다 (이 확인이 없어서 오류 주입에서 틀린 답이 18번 나갔다)."""
    d = JudgeService(time_basis_retry).check(A09, claim_ir(month="2018-10"))
    assert d.action == "RETRY" and d.override is None


def test_inherited_period_counts_as_matching() -> None:
    """후속 질문에 기간이 없으면, 이전 턴의 기간을 그대로 이어받은 경우만 같다고 본다."""
    question = "그럼 같은 조건으로 사고는 몇 건이야?"
    ir = claim_ir(metrics=("accident_count",))
    service = JudgeService(time_basis_retry)

    assert service.check(question, ir, claim_ir()).action == "PASS"
    assert service.check(question, ir, claim_ir(month="2018-10")).action == "RETRY"
    assert service.check(question, ir, None).action == "RETRY"


@pytest.mark.parametrize(
    "question",
    [
        "2018년 9월에 접수된 보험금 청구는 몇 건이야?",
        "2018년 9월에 청구한 건은 몇 건이야?",
        "2018년 9월 접수월 기준 청구 건수",
        "작년 9월 보험금 청구는 몇 건이야?",  # 기간을 코드로 확인할 수 없다
    ],
)
def test_stated_basis_or_unreadable_period_is_not_overridden(question: str) -> None:
    d = JudgeService(time_basis_retry).check(question, claim_ir())
    assert d.action == "RETRY" and d.override is None


@pytest.mark.parametrize(
    "ir",
    [
        # 지급조사 청구 건수는 사고발생월·지급월 둘 다 허용 → 재해석으로 바꿀 수 있다
        claim_ir(metrics=("investigated_claim_count",)),
        claim_ir(metrics=("claim_count", "investigated_claim_count")),
        claim_ir("payment_month"),  # 허용되지 않은 기준이 들어간 틀린 IR
    ],
)
def test_retry_is_kept_when_another_basis_is_possible_or_ir_is_wrong(ir: QueryIR) -> None:
    d = JudgeService(time_basis_retry).check(A09, ir)
    assert d.action == "RETRY" and d.override is None


@pytest.mark.parametrize(
    "error_types",
    [["METRIC_CONFUSION"], ["TIME_BASIS_CONFUSION", "FILTER_MISSING"], ["EXTRA_CONDITION"]],
)
def test_retry_with_other_errors_is_kept(error_types: list[str]) -> None:
    def judge(request: JudgeRequest) -> JudgeVerdict:
        return verdict(verdict="RETRY", error_types=error_types, reason="다릅니다.")

    d = JudgeService(judge).check(A09, claim_ir())
    assert d.action == "RETRY" and d.override is None


def test_clarify_and_failure_are_not_overridden() -> None:
    clarify = verdict(verdict="CLARIFY", error_types=["TIME_BASIS_CONFUSION"],
                      reason="어느 달 기준일까요?", clarify_options=["사고월", "접수월"])
    for judge, action in ((lambda r: clarify, "CLARIFY"), (lambda r: None, "ABSTAIN")):
        assert JudgeService(judge).check(A09, claim_ir()).action == action


def test_demo_catalog_has_no_override_for_insurance_metrics() -> None:
    """다른 카탈로그를 주면 그 카탈로그의 지표만 본다."""
    from semantic_layer.service import load_catalog

    service = JudgeService(time_basis_retry, catalog=load_catalog(BUNDLED_CATALOG))
    assert service.check(A09, claim_ir()).action == "RETRY"


def test_group_by_without_request_is_retried_even_if_judge_passes() -> None:
    """질문이 나눠 달라고 하지 않았는데 group_by가 있으면 Judge가 PASS를 내도 RETRY다."""
    ir = claim_ir(metrics=("accident_count",), group_by=("accident_month",))
    d = JudgeService(passing).check("2018년 9월 사고는 몇 건이야?", ir)

    assert d.action == "RETRY" and d.override == "GROUP_BY_WITHOUT_REQUEST"
    assert d.failure_code == "JUDGE_EXTRA_CONDITION"
    assert d.error_types == ("EXTRA_CONDITION",)
    assert "group_by: accident_month" in d.message


def test_group_by_check_keeps_judge_errors_and_runs_on_judge_failure() -> None:
    ir = claim_ir(group_by=("accident_month",))

    def judge(request: JudgeRequest) -> JudgeVerdict:
        return verdict(verdict="RETRY", error_types=["METRIC_CONFUSION"], reason="지표가 다릅니다.")

    d = JudgeService(judge).check(A09, ir)
    assert d.failure_code == "JUDGE_METRIC_CONFUSION"
    assert d.error_types == ("METRIC_CONFUSION", "EXTRA_CONDITION")
    assert d.message.startswith("지표가 다릅니다. ")
    assert JudgeService(lambda r: None).check(A09, ir).action == "RETRY"
    # 기간 기준 RETRY도 PASS로 바뀌지 않는다 (group_by 검사가 먼저다)
    assert JudgeService(time_basis_retry).check(A09, ir).action == "RETRY"


@pytest.mark.parametrize(
    ("question", "previous_ir", "context"),
    [
        ("2018년 9월 청구 건수를 사고월별로 보여줘", None, []),
        ("2018년 9월 청구를 달마다 나눠서 보여줘", None, []),
        # 이전 턴에서 이미 나눠 보던 것을 이어받음
        ("그럼 피해자로는?", claim_ir(group_by=("accident_month",)), []),
        # 재질문 전에 사용자가 한 말에 나눠 달라는 표현이 있음
        ("2018년 9월", None, ["청구 건수를 월별로 보여줘"]),
    ],
)
def test_requested_or_inherited_group_by_is_not_flagged(question, previous_ir, context) -> None:
    ir = claim_ir(group_by=("accident_month",))
    d = JudgeService(passing).check(question, ir, previous_ir, confirmed_context=context)
    assert d.action == "PASS" and d.override is None


def test_group_by_check_leaves_clarify_and_ungrouped_ir_alone() -> None:
    clarify = verdict(verdict="CLARIFY", reason="?", clarify_options=["가", "나"])
    grouped = claim_ir(group_by=("accident_month",))
    assert JudgeService(lambda r: clarify).check(A09, grouped).action == "CLARIFY"
    assert JudgeService(passing).check(A09, claim_ir()).action == "PASS"
