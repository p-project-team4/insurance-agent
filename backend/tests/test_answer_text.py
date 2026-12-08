"""엔진 결과 표 → 답변 문장 (실제 엔진은 answer를 비워 둔다)."""

from __future__ import annotations

import pytest

from query_service.answer_text import compose_answer
from query_service.contracts import QueryRequest
from query_service.mocks import mock_components
from query_service.ports import EngineResult
from query_service.service import QueryService

IR = {
    "subject": "738333",
    "metrics": ["claim_count"],
    "period": {"start": "2018-06", "end": "2020-06", "date_type": "accident_month"},
}


def test_single_count() -> None:
    assert compose_answer(["claim_count"], [[17]], IR) == (
        "2018년 6월~2020년 6월(사고발생월 기준) 보험금 청구 건수는 17건입니다."
    )


def test_amount_with_unit_and_role() -> None:
    text = compose_answer(["paid_amount_sum"], [[1234567]], {**IR, "role": "victim"})
    assert "피해자로 관련된 건" in text
    assert "기록된 보험금 지급액 합계는 1,234,567천원입니다." in text


def test_null_sum_is_not_zero() -> None:
    """기록이 없어 비운 합계(NULL)는 0원이라고 말하지 않는다 (#46)."""
    text = compose_answer(["paid_amount_sum"], [[None]], IR, empty_reason="NO_MATCH")
    assert "0" not in text.split(")", 1)[1]
    assert "조건에 맞는 기록이 없어 비워 두었습니다" in text


def test_zero_count_with_no_match() -> None:
    text = compose_answer(["claim_count"], [[0]], IR, empty_reason="NO_MATCH")
    assert text.endswith("0건입니다. 조건에 맞는 기록이 없었습니다.")


def test_several_metrics() -> None:
    text = compose_answer(["claim_count", "accident_count"], [[17, 6]], IR)
    assert "보험금 청구 건수는 17건, 보험 사고 건수는 6건입니다." in text


def test_grouped_result_points_to_table() -> None:
    rows = [["201901", 2], ["201902", 1], ["201903", 4]]
    text = compose_answer(["accident_month", "claim_count"], rows, IR, truncated=True)
    assert "사고발생월별 보험금 청구 건수를 3개 구간으로 나눠 표에 정리했습니다." in text
    assert "앞부분만" in text


def test_single_month_and_no_period() -> None:
    one = {**IR, "period": {"start": "2019-03", "end": "2019-03", "date_type": "payment_month"}}
    assert compose_answer(["claim_count"], [[1]], one).startswith("2019년 3월(지급월 기준) ")
    no_period = compose_answer(["claim_count"], [[1]], {"subject": "1"})
    assert no_period == "보험금 청구 건수는 1건입니다."


@pytest.mark.parametrize("columns", [[], ["항목", "값"]])
def test_unknown_columns_give_no_sentence(columns: list[str]) -> None:
    """카탈로그에 없는 컬럼(mock 엔진 표 등)이면 문장을 만들지 않는다."""
    assert compose_answer(columns, [["a", 1]], IR) == ""


# ---------------------------------------------------------------- 응답 연결
class TableOnlyEngine:
    """실제 엔진처럼 표만 주고 answer는 비워 둔다."""

    def __init__(self, answer: str = "") -> None:
        self.answer = answer

    def run(self, ir, scope):
        return EngineResult(answer=self.answer, columns=["claim_count"], rows=[[17]], sql="SELECT")


def _ask(engine) -> str:
    components = mock_components()
    components.engine = engine
    service = QueryService(components)
    request = QueryRequest(session_id="ans", question="보험금 청구는 몇 건이야?", target="1")
    resp = service.ask(request)
    assert resp.status == "ANSWER"
    return resp.answer


def test_response_fills_answer_when_engine_gives_none() -> None:
    assert _ask(TableOnlyEngine()).endswith("보험금 청구 건수는 17건입니다.")


def test_engine_sentence_is_kept() -> None:
    assert _ask(TableOnlyEngine(answer="엔진 문장")) == "엔진 문장"
