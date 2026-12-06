from decimal import Decimal

import pytest

from eval_harness import Outcome, Question, classify, rows_match
from eval_harness.scoring import score


def test_row_order_and_column_order_are_ignored() -> None:
    expected = [["201910", 600], ["201911", 400]]
    assert rows_match(expected, [["201911", 400], ["201910", 600]])
    assert rows_match(expected, [[600, "201910"], [400, "201911"]])  # 열 순서만 바뀜


def test_column_order_must_be_the_same_for_every_row() -> None:
    # 리뷰에서 나온 경우: 한 행만 값이 뒤바뀐 결과는 정답이 아니다.
    expected = [["201901", 100], ["201902", 300]]
    assert rows_match(expected, [[100, "201901"], [300, "201902"]])
    assert not rows_match(expected, [["201901", 100], [300, "201902"]])  # 한 행만 뒤바뀜
    assert not rows_match(expected, [["201901", 300], ["201902", 100]])  # 월과 금액의 짝이 틀림
    # 그룹 키와 집계값이 뒤바뀐 결과 (월 자리에 값, 값 자리에 월이 행마다 섞임)
    assert not rows_match([["201910", 600], ["201911", 400]], [[600, "201910"], ["201911", 400]])


def test_three_columns_and_different_shapes() -> None:
    expected = [["a", 1, 10], ["b", 2, 20]]
    assert rows_match(expected, [[20, "b", 2], [10, "a", 1]])
    assert not rows_match(expected, [[20, "b", 2], [1, "a", 10]])
    assert not rows_match([[1]], [[1, 2]])
    assert not rows_match([[1], [2]], [[1]])
    assert rows_match([], []) and not rows_match([], [[1]])


def test_numbers_match_across_formats() -> None:
    assert rows_match([[1000]], [[1000.0]])
    assert rows_match([[1000]], [[Decimal("1000.00")]])
    assert rows_match([["201910", 600]], [[201910, 600]])
    assert not rows_match([[1000]], [[3000]])


def test_large_integers_are_not_rounded_together() -> None:
    assert not rows_match([[10**28]], [[10**28 + 1]])
    assert rows_match([[10**28 + 1]], [[Decimal(10**28 + 1)]])


def test_signed_zero_equals_zero() -> None:
    assert rows_match([[0]], [[-0.0]])
    assert rows_match([[0]], [[Decimal("0.00")]])


def test_none_and_zero_are_different() -> None:
    assert not rows_match([[0]], [[None]])
    assert rows_match([[None]], [[None]])


def test_duplicate_rows_are_counted() -> None:
    assert not rows_match([[1], [1]], [[1]])
    assert not rows_match([[1]], [])
    assert rows_match([], [])


def test_text_is_compared_after_trimming() -> None:
    assert rows_match([["insured", 2]], [[" insured ", 2]])
    assert not rows_match([["insured", 2]], [["victim", 2]])


ANSWER_Q = Question(id="a", question="몇 건이야?", expected_status="ANSWER", expected_rows=[[3]])
REFUSE_Q = Question(id="b", question="건수 알려줘", expected_status="CLARIFY")


@pytest.mark.parametrize(
    ("question", "outcome", "verdict"),
    [
        (ANSWER_Q, Outcome(status="ANSWER", rows=[[3]]), "correct_answer"),
        (ANSWER_Q, Outcome(status="ANSWER", rows=[[9]]), "wrong_answer"),
        (ANSWER_Q, Outcome(status="CLARIFY"), "unneeded_refusal"),
        (ANSWER_Q, Outcome(status="ABSTAIN"), "unneeded_refusal"),
        (REFUSE_Q, Outcome(status="ANSWER", rows=[[3]]), "wrong_answer"),
        (REFUSE_Q, Outcome(status="CLARIFY"), "correct_refusal"),
        (REFUSE_Q, Outcome(status="BLOCK"), "correct_refusal"),
        (ANSWER_Q, Outcome(status="ERROR"), "error"),
        (REFUSE_Q, Outcome(status="ERROR"), "error"),
    ],
)
def test_classification_table(question: Question, outcome: Outcome, verdict: str) -> None:
    assert classify(question, outcome) == verdict


def test_score_keeps_whether_the_refusal_kind_matches() -> None:
    same = score("B1", REFUSE_Q, 1, Outcome(status="CLARIFY", reason_code="CLARIFY_AMBIGUOUS_IR"))
    other = score("B1", REFUSE_Q, 2, Outcome(status="ABSTAIN", seconds=1.5))
    assert (same.verdict, same.status_match) == ("correct_refusal", True)
    assert (other.verdict, other.status_match) == ("correct_refusal", False)
    assert same.reason_code == "CLARIFY_AMBIGUOUS_IR" and other.seconds == 1.5
