from pathlib import Path

import pytest
from insurance_common import Status
from pydantic import ValidationError

from eval_harness import Outcome, Question, load_questions

EXAMPLE = Path(__file__).resolve().parents[1] / "questions" / "example.yaml"


def test_answer_question_needs_expected_rows() -> None:
    q = Question(id="q1", question="몇 건이야?", expected_status="ANSWER", expected_rows=[[3]])
    assert q.expected_status is Status.ANSWER
    with pytest.raises(ValidationError, match="expected_rows"):
        Question(id="q1", question="몇 건이야?", expected_status="ANSWER")


def test_refusal_question_must_not_have_expected_rows() -> None:
    Question(id="q2", question="건수 알려줘", expected_status="CLARIFY")
    with pytest.raises(ValidationError, match="expected_rows"):
        Question(id="q2", question="건수 알려줘", expected_status="CLARIFY", expected_rows=[[1]])


def test_error_cannot_be_expected() -> None:
    with pytest.raises(ValidationError, match="ERROR"):
        Question(id="q3", question="질문", expected_status="ERROR")


def test_unknown_field_and_bad_id_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Question(id="q4", question="질문", expected_status="BLOCK", answer=1)
    with pytest.raises(ValidationError):
        Question(id="질문 1", question="질문", expected_status="BLOCK")


def test_seconds_must_be_a_finite_non_negative_number() -> None:
    for bad in (float("nan"), float("inf"), -1.0):
        with pytest.raises(ValidationError):
            Outcome(status="ANSWER", rows=[[1]], seconds=bad)


def test_id_longer_than_32_characters_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Question(id="q" * 33, question="질문", expected_status="BLOCK")


def test_example_file_loads() -> None:
    questions = load_questions(EXAMPLE)
    assert [q.id for q in questions] == ["ex-answer", "ex-follow-up", "ex-clarify", "ex-abstain"]
    assert questions[1].setup == ["선택한 조사 대상의 2019년 보험금 청구는 몇 건이야?"]
    assert questions[0].target == "9000601"


def test_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "q.yaml"
    path.write_text(
        "- {id: a, question: 질문, expected_status: BLOCK}\n"
        "- {id: a, question: 다른 질문, expected_status: ABSTAIN}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="겹칩니다: a"):
        load_questions(path)


def test_file_must_be_a_list(tmp_path: Path) -> None:
    path = tmp_path / "q.yaml"
    path.write_text("id: a\n", encoding="utf-8")
    with pytest.raises(ValueError, match="목록"):
        load_questions(path)
