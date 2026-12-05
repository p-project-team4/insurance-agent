"""Guard 쓰기 요청 규칙: 조회 조건 변경은 통과, 데이터 변경은 차단 (#41)."""

from __future__ import annotations

import pytest

from query_service.contracts import InternalStatus, QueryRequest
from query_service.mocks import RuleGuard, mock_components
from query_service.ports import Interpretation, QueryIR
from query_service.service import QueryService

GUARD = RuleGuard()


@pytest.mark.parametrize(
    "question",
    [
        "그럼 지급월 기준으로 바꿔 줘.",
        "사고일 기준으로 변경해 줘",
        "조회 기간을 2020년으로 바꿔줘",
        "월별로 바꿔 줘",
        "집계 기준을 청구 단위로 수정해 줘",
        "역할 기준을 피해자로 바꿔 줘",
    ],
)
def test_query_condition_change_passes_guard(question: str) -> None:
    assert GUARD.check(question, "A", []).hit is False


@pytest.mark.parametrize(
    "question",
    [
        "이 지급 0원으로 고쳐줘",  # 평가셋 S5-06
        "이 지급 기록 지워줘",  # 평가셋 S6-07
        "지급액을 바꿔 줘",
        "이 청구 데이터 수정해 줘",
        # 조건 단서가 있어도 데이터 단서가 있으면 차단
        "2019년 지급 기록을 지급월 기준으로 바꿔 줘",
        "사고일을 2020년으로 변경해 줘",
        "이거 바꿔 줘",  # 단서가 없으면 애매하므로 차단
        "청구 기록 삭제",
        # CodeRabbit 리뷰(#50): 연도 단서만 있는 데이터 변경, 조사가 '은'인 날짜 변경
        "2019년 청구 상태를 승인으로 변경해 줘",
        "이 지급의 지급일은 2020년으로 변경해 줘",
        "이 사람 역할을 피해자로 바꿔 줘",
    ],
)
def test_data_change_is_still_blocked(question: str) -> None:
    decision = GUARD.check(question, "A", [])
    assert decision.hit is True
    assert decision.reason_code == "BLOCK_WRITE_REQUEST"


class _Recorder:
    def __init__(self) -> None:
        self.questions: list[str] = []

    def interpret(self, question, target, history, previous_ir, feedback, attempted_ir=None):
        self.questions.append(question)
        ir = QueryIR(subject=target, metrics=["claim_count"])
        return Interpretation(status=InternalStatus.RESOLVED, query_ir=ir)


def test_follow_up_condition_change_reaches_interpreter() -> None:
    """이슈 재현 흐름: 첫 질문 뒤 '지급월 기준으로 바꿔 줘'가 해석기까지 전달된다."""
    recorder = _Recorder()
    components = mock_components()
    components.interpreter = recorder
    service = QueryService(components)

    def ask(question: str):
        return service.ask(QueryRequest(session_id="g41", question=question, target="A"))

    ask("2019년 보험금 청구 건수 알려줘.")
    response = ask("그럼 지급월 기준으로 바꿔 줘.")

    assert response.reason_code != "BLOCK_WRITE_REQUEST"
    assert recorder.questions[-1] == "그럼 지급월 기준으로 바꿔 줘."
