"""결과 탭(표 / 타임라인 / 연결 표) 판단과 표시 값 테스트."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from client import normalize  # noqa: E402
from mock_data import mock_answer  # noqa: E402
from reason_codes import reason_label  # noqa: E402
from views import (  # noqa: E402
    fmt_month, fmt_value, has_links, has_timeline, link_rows, result_views, timeline_events, timeline_legend,
)

PAY = {
    "columns": ["지급월", "지급사유", "지급액(천원)"],
    "rows": [["202405", "대물", 800], ["202404", "대인", 1200], ["202406", "대인", 450]],
}


def resp(table, group_by=None):
    ir = None if group_by is None else {"subject": "A", "group_by": group_by}
    return {"status": "ANSWER", "table": table, "evidence": {"query_ir": ir}}


def test_timeline_when_grouped_by_month():
    assert has_timeline(resp(PAY, ["payment_month", "payment_reason"]))
    assert result_views(resp(PAY, ["payment_month"])) == ["표", "타임라인"]


def test_no_timeline_without_month_group_by():
    assert not has_timeline(resp(PAY, ["payment_reason"]))
    assert not has_timeline(resp(PAY, []))
    assert not has_timeline(resp(PAY))                       # query_ir 없음


def test_no_timeline_for_single_month():
    one = {"columns": ["청구번호", "사고발생월"], "rows": [["CLM-0001", "202403"]]}
    assert not has_timeline(resp(one, ["accident_month"]))


def test_no_timeline_when_month_values_not_yyyymm():
    t = {"columns": ["월", "건수"], "rows": [["2024-03", 1], ["2024-04", 2]]}
    assert not has_timeline(resp(t, ["accident_month"]))


def test_links():
    t = {"columns": ["피해자(가명)", "등장 사고 수", "A의 역할", "상대 역할"], "rows": [["V-102", 2, "피보험자", "피해자"]]}
    assert has_links(resp(t)) and result_views(resp(t)) == ["표", "연결 표"]
    assert not has_links(resp(PAY))


def test_no_views_without_rows():
    assert result_views(resp(None)) == []
    assert result_views(resp({"columns": ["a"], "rows": []})) == []


def test_timeline_events_sorted_and_formatted():
    ev = timeline_events(PAY)
    assert [e["month"] for e in ev] == ["2024.04", "2024.05", "2024.06"]
    assert ev[0]["text"] == "대인 · 1,200"
    assert timeline_legend(PAY) == "지급사유 · 지급액(천원)"


def test_link_rows():
    t = {"columns": ["연루자(가명)", "A의 역할"], "rows": [["V-102", "피해자"]]}
    assert link_rows(t) == [{"title": "V-102", "items": [("A의 역할", "피해자")]}]


def test_formatters():
    assert fmt_month("202403") == "2024.03" and fmt_month("서울") == "서울"
    assert fmt_value(1200) == "1,200" and fmt_value(None) == "-" and fmt_value(1.5) == "1.5"


def test_mock_payment_answer_gets_timeline():
    r = normalize(mock_answer("지급은 어떻게 나갔어?", "A"))
    assert result_views(r) == ["표", "타임라인"]


def test_mock_basic_info_has_no_timeline():
    r = normalize(mock_answer("A 청구 건 기본 정보 좀 보여줘", "A"))
    assert result_views(r) == ["표"]


def test_mock_s2_gets_links():
    r = normalize(mock_answer("그 사고들에 같은 피해자가 또 나와?", "A"))
    assert "연결 표" in result_views(r)


def test_new_reason_codes():
    assert reason_label("BLOCK_SCOPE_VIOLATION").startswith("요청 대상자 조회 권한 범위 밖")
    assert reason_label("CLARIFY_NO_DATE_TYPE").startswith("기간 기준 날짜")


# ---------- CodeRabbit 리뷰 반영 ----------

def test_integer_amount_is_not_month():
    t = {"columns": ["지급액(천원)", "지급월"], "rows": [[202401, "202405"], [202402, "202404"]]}
    from views import month_column
    assert month_column(t) == 1                                 # 정수 금액 열이 아니라 지급월 열
    assert [e["month"] for e in timeline_events(t)] == ["2024.04", "2024.05"]


def test_empty_month_not_counted():
    t = {"columns": ["지급월", "지급액"], "rows": [["202404", 100], [None, 200]]}
    assert not has_timeline(resp(t, ["payment_month"]))        # 유효한 달은 하나뿐
    t2 = {"columns": ["지급월", "지급액"], "rows": [["202404", 100], [None, 200], ["202405", 50]]}
    assert has_timeline(resp(t2, ["payment_month"]))
    assert [e["month"] for e in timeline_events(t2)] == ["2024.04", "2024.05"]   # 빈 월 행은 찍지 않음


def test_invalid_month_value_rejected():
    t = {"columns": ["월", "건수"], "rows": [["202413", 1], ["202400", 2]]}
    assert not has_timeline(resp(t, ["accident_month"]))
