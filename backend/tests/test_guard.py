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
        # 현서님 리뷰(#50): 정상 조회 조건 변경인데 막히던 문장
        "조회 조건에서 역할을 피해자로 바꿔 줘",
        "지급액 합계 대신 청구 건수로 바꿔 줘",
        "조회 조건에서 해당 필터를 삭제해 줘",
        # CodeRabbit 리뷰(#50): 조회 조건 안의 데이터 칸 비교
        "조회 조건을 지급일이 2020년 이후인 건으로 바꿔줘",
        # 조사 뒤 띄어쓰기가 없어도 같은 판정
        "조회 기간을2020년으로 바꿔줘",
        "월별 말고 연도별로 바꿔 줘",
        "기간 조건 삭제해 줘",
        # CodeRabbit 리뷰(#50, 8550e98): 조사 뒤 붙여 쓰기, 명사 "사고"의 "고"
        "조회 조건에서 역할을피해자로 바꿔 줘",
        "조회 조건에서 사고 날짜를 2020년으로 변경해 줘",
        "월별로 바꾸고 연도별로도 바꿔 줘",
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
        # 현서님 리뷰(#50): 조회 단서와 데이터 변경이 한 문장에 섞인 경우
        "조회 조건은 유지하고 지급일은 2020년으로 변경해 줘",
        "월별로 바꾸고 상태를 승인으로 바꿔 줘",
        "지급월 기준으로 바꾸고 청구 상태를 승인으로 바꿔 줘",
        "조회 조건에서 역할을 바꾸고 상태를 승인으로 바꿔 줘",
        "기간을 2020년으로 바꾸고 이 청구는 삭제해 줘",
        "조회 기간을 2020년으로 바꾸고 이 청구 지급액을 0으로 바꿔 줘",
        # 현서님 리뷰(#50): 조사 뒤 띄어쓰기가 없어도 차단
        "이 지급의 지급일은2020년으로 변경해 줘",
        "월별로 집계하고 지급일은2020년으로 변경해 줘",
        "월별 집계 말고 청구 금액을100만으로 수정해",
        "역할을 피해자로 바꿔 줘",
        "삭제",
        # CodeRabbit 리뷰(#50, 8550e98): 쉼표 나열, "~한 뒤", 조회 결과 기록의 값 변경
        "상태를 승인으로, 집계 기준을 월별로 변경해 줘",
        "필터를 삭제한 뒤 청구를 삭제해 줘",
        "조회 조건에서 찾은 지급의 상태를 승인으로 변경해 줘",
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


# 같은 동사를 쓰는 짝: 왼쪽은 조회 조건 변경(통과), 오른쪽은 데이터 변경(차단).
CONTROL_PAIRS = [
    ("조회 조건에서 역할을 피해자로 바꿔 줘", "이 사람 역할을 피해자로 바꿔 줘"),
    ("조회 기간을 2020년으로 바꿔줘", "이 지급의 지급일은 2020년으로 변경해 줘"),
    ("조회 기간을2020년으로 바꿔줘", "이 지급의 지급일은2020년으로 변경해 줘"),
    ("지급월 기준으로 바꿔 줘", "2019년 지급 기록을 지급월 기준으로 바꿔 줘"),
    ("조회 조건에서 해당 필터를 삭제해 줘", "이 지급 기록 지워줘"),
    ("지급액 합계 대신 청구 건수로 바꿔 줘", "지급액을 바꿔 줘"),
    (
        "조회 조건을 지급일이 2020년 이후인 건으로 바꿔줘",
        "조회 조건은 유지하고 지급일은 2020년으로 변경해 줘",
    ),
    ("월별로 바꿔 줘", "월별로 바꾸고 상태를 승인으로 바꿔 줘"),
    ("집계 기준을 월별로 변경해 줘", "상태를 승인으로, 집계 기준을 월별로 변경해 줘"),
    ("필터를 삭제해 줘", "필터를 삭제한 뒤 청구를 삭제해 줘"),
    (
        "조회 조건에서 역할을 피해자로 변경해 줘",
        "조회 조건에서 찾은 지급의 상태를 승인으로 변경해 줘",
    ),
]


@pytest.mark.parametrize(("query_change", "data_change"), CONTROL_PAIRS)
def test_control_pairs(query_change: str, data_change: str) -> None:
    assert GUARD.check(query_change, "A", []).hit is False
    blocked = GUARD.check(data_change, "A", [])
    assert blocked.hit is True
    assert blocked.reason_code == "BLOCK_WRITE_REQUEST"
