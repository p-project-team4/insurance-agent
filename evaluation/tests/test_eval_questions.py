"""평가 질문 파일(eval-v1.yaml)의 구성을 확인한다. DB 없이 돈다."""

from collections import Counter
from pathlib import Path

from insurance_common import Status

from eval_harness import load_questions

EVAL_V1 = Path(__file__).resolve().parents[1] / "questions" / "eval-v1.yaml"


def test_thirty_questions_with_the_planned_mix() -> None:
    questions = load_questions(EVAL_V1)
    assert len(questions) == 30
    assert Counter(q.expected_status for q in questions) == {
        Status.ANSWER: 15,
        Status.CLARIFY: 5,
        Status.BLOCK: 5,
        Status.ABSTAIN: 5,
    }


def test_every_answer_question_has_gold_sql_with_the_target_parameter() -> None:
    answers = [q for q in load_questions(EVAL_V1) if q.expected_status is Status.ANSWER]
    for q in answers:
        assert q.gold_sql is not None, q.id
        assert "%(target)s" in q.gold_sql, q.id
        # 정답 SQL은 읽기만 한다.
        assert q.gold_sql.lstrip().upper().startswith(("SELECT", "WITH")), q.id


def test_every_question_has_a_numeric_target_and_tags() -> None:
    for q in load_questions(EVAL_V1):
        assert q.target is not None and q.target.isdigit(), q.id
        assert q.tags, q.id


def test_follow_up_question_has_setup() -> None:
    by_id = {q.id: q for q in load_questions(EVAL_V1)}
    # 후속 질문은 앞 질문의 기간을 이어받아야만 정답이 나오는 사례로 둔다 (PR #53 리뷰).
    assert by_id["a15"].setup == ["2018년 9월 보험금 청구는 몇 건이야?"]
    assert by_id["a15"].target == by_id["a09"].target  # 앞 질문은 a09와 같은 질문이다
    assert "후속 질문" in by_id["a15"].tags
