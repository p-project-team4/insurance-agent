"""화면 개편: 빈 값(NULL) 표시, 표 옆 차트, 표 아래 Note, 질의 카드, 상단 상태 줄, mock 반환 행 수 테스트."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mock_data import MOCK  # noqa: E402
from report import build_report, make_item  # noqa: E402
from theme import STAGE_CLASS, chip, kv_table, note_block  # noqa: E402
from views import (  # noqa: E402
    BLOCKED_QUESTION,
    card_question,
    chart_spec,
    fmt_value,
    has_blank_cell,
    pipeline_stages,
    table_notes,
)
from workbench import request_summary  # noqa: E402

# ---------- 빈 값(NULL) ----------


def test_blank_cells_show_dash_and_zero_stays_zero():
    # 표로 바꾸면 숫자 열의 None은 NaN이 된다. 둘 다 "-"로, 0은 0으로 (#49 "기록 없음"과 "실제 0원" 구분)
    assert fmt_value(None) == "-"
    assert fmt_value(float("nan")) == "-"
    assert fmt_value(0) == "0"
    assert fmt_value(1200) == "1,200"


def test_report_table_shows_dash_for_blank_cell():
    resp = {"status": "ANSWER", "answer": "", "message": "", "reason_code": None, "request_id": None,
            "table": {"columns": ["지급월", "지급액(천원)"], "rows": [["202404", None], ["202405", 0]]},
            "evidence": {"applied_rules": [], "scope": {}, "row_count": 2, "empty_reason": "NO_MATCH",
                         "validation": [], "sql": None, "query_ir": None}}
    report = build_report([make_item("지급액 합계", resp)], "9000101")
    assert "| 202404 | - |" in report
    assert "| 202405 | 0 |" in report


# ---------- 표 옆 차트 ----------


def test_chart_line_for_months_and_bar_for_categories():
    months = {"columns": ["지급월", "지급액"], "rows": [["202404", 1200], ["202405", None], ["202406", 450]]}
    assert chart_spec(months) == {"x": 0, "y": 1, "kind": "line"}
    reasons = {"columns": ["지급사유", "건수"], "rows": [["대인", 2], ["대물", 1]]}
    assert chart_spec(reasons) == {"x": 0, "y": 1, "kind": "bar"}


def test_no_chart_when_first_column_repeats():
    # 사고월 × 지급월 집계처럼 첫 열이 겹치면 두 열 차트로는 값이 합쳐 보인다
    table = {"columns": ["사고월", "지급월", "지급액"],
             "rows": [["201910", "201910", 600], ["201910", "201911", 400], ["201911", "201911", 300]]}
    assert chart_spec(table) is None


def test_no_chart_when_first_column_has_blank():
    table = {"columns": ["보험종류", "지급 건수"], "rows": [["대인", 2], [None, 1], ["대물", 3]]}
    assert chart_spec(table) is None


def test_no_chart_when_first_column_has_structured_cells():
    for cell in (["대인"], {"이름": "대인"}):
        table = {"columns": ["보험종류", "지급 건수"], "rows": [[cell, 2], ["대물", 3]]}
        assert chart_spec(table) is None


def test_no_chart_for_single_row_or_numbers_only():
    assert chart_spec({"columns": ["사고 건수", "청구 건수"], "rows": [[3, 4]]}) is None
    assert chart_spec({"columns": ["지급월", "지급액"], "rows": [["202404", 1200]]}) is None
    assert chart_spec({"columns": ["지급월", "지급액"], "rows": [["202404", 1200], ["202405", None]]}) is None
    assert chart_spec(None) is None


# ---------- 표 아래 Note ----------


def test_notes_show_returned_rows_truncation_blank_and_disclaimer():
    resp = {"table": {"columns": ["월", "금액"], "rows": [["202404", None], ["202405", 10]]},
            "evidence": {"scope": {"요청 대상자": "9000101"}, "row_count": 2, "truncated": True}}
    notes = dict(table_notes(resp, ["지급 건 단위로 집계"]))
    assert notes["적용 기준"] == "지급 건 단위로 집계"
    assert notes["조회 범위"] == "요청 대상자: 9000101"
    assert notes["반환 행 수"] == "2행 (행 수 상한으로 앞부분만 반환)"
    assert "0과 다르며" in notes["빈 칸(-)"]
    assert "기록이 없" not in notes["빈 칸(-)"]  # NULL만으로 기록 없음이라고 단정하지 않는다
    assert "판단이 아닙니다" in notes["유의"]


def test_notes_skip_blank_line_when_no_blank_cell():
    resp = {"table": {"columns": ["월", "금액"], "rows": [["202404", 0]]}, "evidence": {"row_count": 1}}
    assert "빈 칸(-)" not in dict(table_notes(resp, []))
    assert has_blank_cell(resp["table"]) is False


# ---------- 질의 카드·HTML 조각 ----------


def test_blocked_question_is_not_shown_on_card():
    assert card_question("A 주민번호 알려줘", "BLOCK") == BLOCKED_QUESTION
    assert card_question("지급은 어떻게 나갔어?", "ANSWER") == "지급은 어떻게 나갔어?"
    assert card_question(None, "ANSWER") == ""


def test_html_pieces_escape_response_text():
    assert "<script>" not in kv_table([("요청 대상자", "<script>x</script>")])
    assert "<b>" not in note_block([("조회 범위", "<b>x</b>")]).split("Note.<br>")[1].replace("<b>조회 범위</b>", "")
    assert kv_table([]) == ""
    assert "조회 완료 ANSWER" in chip("ANSWER")
    assert "NEW_STATUS" in chip("NEW_STATUS")  # 모르는 상태도 깨지지 않게


def test_every_pipeline_state_has_a_color():
    responses = [
        {"status": "ANSWER", "evidence": {"query_ir": {"x": 1}, "sql": "S", "row_count": 1,
                                          "validation": [{"check": "c", "result": r}]}}
        for r in ("통과", "해당 없음", "꺼짐", "실패")
    ] + [
        {"status": "ANSWER", "evidence": {}},
        {"status": "CLARIFY", "reason_code": "CLARIFY_UNDEFINED_ROLE", "evidence": {}},
        {"status": "BLOCK", "reason_code": "BLOCK_PII", "evidence": {}},
        {"status": "ABSTAIN", "reason_code": "ABSTAIN_RESULT_INVALID", "evidence": {}},
        {"status": "ERROR", "evidence": {}},
    ]
    states = {s["state"] for r in responses for s in pipeline_stages(r)}
    assert states <= set(STAGE_CLASS)


# ---------- 상단 상태 줄 ----------


def test_request_summary_counts():
    msgs = [{"role": "user", "text": "q1"}, {"role": "assistant", "resp": {"status": "ANSWER"}},
            {"role": "user", "text": "q2"}, {"role": "assistant", "resp": {"status": "BLOCK"}},
            {"role": "user", "text": "q3"}, {"role": "assistant", "resp": {"status": "ABSTAIN"}}]
    assert request_summary([], 0) == {"state": "대기", "questions": 0, "withheld": 0, "report": 0}
    assert request_summary(msgs, 0) == {"state": "조사 중", "questions": 3, "withheld": 2, "report": 0}
    assert request_summary(msgs, 1)["state"] == "회신 준비"


# ---------- mock 반환 행 수 (#73 CodeRabbit 지적) ----------


def test_mock_row_count_matches_returned_table_rows():
    wrong = [q for q, r in MOCK.items()
             if r.get("table") and r["table"].get("rows") is not None
             and r["evidence"].get("row_count") != len(r["table"]["rows"])]
    assert wrong == []
