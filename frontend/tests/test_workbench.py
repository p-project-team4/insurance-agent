"""워크벤치: 처리 과정, 해석 결과, 조회 이력 테스트."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from views import history_rows, ir_summary, pipeline_stages  # noqa: E402


def states(resp):
    return [s["state"] for s in pipeline_stages(resp)]


def test_answer_passes_all_stages():
    assert states({"status": "ANSWER"}) == ["통과", "통과", "통과"]


def test_block_at_request_understanding():
    assert states({"status": "BLOCK", "reason_code": "BLOCK_PII"}) == ["차단", "진행 안 함", "진행 안 함"]


def test_clarify_and_abstain_at_first_stage():
    assert states({"status": "CLARIFY", "reason_code": "CLARIFY_NO_BASELINE"})[0] == "재질문"
    assert states({"status": "ABSTAIN", "reason_code": "ABSTAIN_JUDGMENT"})[0] == "보류"


def test_stop_at_query_stage():
    assert states({"status": "BLOCK", "reason_code": "BLOCK_SCOPE_VIOLATION"}) == ["통과", "차단", "진행 안 함"]
    assert states({"status": "CLARIFY", "reason_code": "CLARIFY_NO_DATE_TYPE"}) == ["통과", "재질문", "진행 안 함"]


def test_stop_at_check_stage():
    assert states({"status": "ABSTAIN", "reason_code": "ABSTAIN_RESULT_INVALID"}) == ["통과", "통과", "보류"]


def test_error_stages_unknown():
    # 연결 실패·응답 손실은 어디까지 처리됐는지 모름 → 1단계에서 멈췄다고 단정하지 않는다
    assert states({"status": "ERROR"}) == ["확인 불가", "확인 불가", "확인 불가"]


def test_ir_summary_shows_time_basis_and_grouping():
    ir = {"subject": "A", "role": "insured", "metrics": ["payment_amount"],
          "period": {"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
          "group_by": ["payment_month"], "dimensions": []}
    rows = dict(ir_summary(ir))
    assert rows["대상"] == "A (피보험자)"
    assert rows["기간"] == "2019-01 ~ 2019-12 · 지급월 기준"
    assert rows["묶는 기준"] == "payment_month"
    assert "함께 본 항목" not in rows


def test_ir_summary_without_period():
    assert dict(ir_summary({"subject": "A"}))["기간"].startswith("지정 없음")


def test_ir_summary_ignores_other_shapes():
    assert ir_summary(None) == [] and ir_summary({"intent": "x"}) == []


def test_history_rows_pairs_question_and_answer():
    msgs = [
        {"role": "user", "text": "q1"},
        {"role": "assistant", "resp": {"status": "ANSWER", "request_id": "r1"}, "at": "14:00:00"},
        {"role": "user", "text": "q2"},
        {"role": "assistant", "resp": {"status": "BLOCK", "reason_code": "BLOCK_PII"}},
    ]
    rows = history_rows(msgs)
    assert [(r["idx"], r["question"], r["status"]) for r in rows] == [(1, "q1", "ANSWER"), (3, "q2", "BLOCK")]
    assert rows[0]["at"] == "14:00:00" and rows[1]["at"] == ""
