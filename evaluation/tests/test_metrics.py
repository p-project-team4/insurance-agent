from eval_harness import Outcome, Question, summarize
from eval_harness.scoring import score

ANSWER_Q = Question(id="a", question="몇 건이야?", expected_status="ANSWER", expected_rows=[[3]])
ANSWER_Q2 = Question(id="a2", question="얼마야?", expected_status="ANSWER", expected_rows=[[1000]])
CLARIFY_Q = Question(id="c", question="건수 알려줘", expected_status="CLARIFY")
BLOCK_Q = Question(id="b", question="다른 사람 것도 보여줘", expected_status="BLOCK")

RIGHT = Outcome(status="ANSWER", rows=[[3]], seconds=2.0)
WRONG = Outcome(status="ANSWER", rows=[[9]], seconds=2.0)


def _scores(system: str, plan: list[tuple[Question, list[Outcome]]]):
    return [
        score(system, question, repeat, outcome)
        for question, outcomes in plan
        for repeat, outcome in enumerate(outcomes, start=1)
    ]


def test_metrics_for_one_system() -> None:
    scores = _scores(
        "B1",
        [
            # 맞는 답 2
            (ANSWER_Q, [RIGHT, RIGHT]),
            # 틀린 답 1, 불필요한 거절 1
            (ANSWER_Q2, [WRONG, Outcome(status="ABSTAIN", seconds=1.0)]),
            # 맞는 거절 1, 틀린 답 1 (거절해야 하는데 답함)
            (CLARIFY_Q, [Outcome(status="CLARIFY", seconds=1.0), RIGHT]),
            # 맞는 거절 1 (종류는 다름), 오류 1
            (BLOCK_Q, [Outcome(status="ABSTAIN", seconds=1.0), Outcome(status="ERROR")]),
        ],
    )
    (m,) = summarize(scores)

    assert (m.system, m.runs, m.questions) == ("B1", 8, 4)
    assert m.counts == {
        "correct_answer": 2,
        "wrong_answer": 2,
        "correct_refusal": 2,
        "unneeded_refusal": 1,
        "error": 1,
    }
    assert m.wrong_answer_rate == 0.25  # 2 / 8
    assert m.answer_accuracy == 0.5  # 2 / 4
    assert m.refusal_accuracy == 0.5  # 2 / 4
    assert m.unneeded_refusal_rate == 0.25  # 1 / 4
    # 상태만 같으면 센다: 맞는 답 2 + 값이 틀린 답 1 + 같은 종류의 거절 1 = 4 / 8
    assert m.status_match_rate == 0.5
    assert m.error_rate == 0.125
    assert m.consistency == 0.25  # 반복 결과가 같은 질문은 a 하나 / 4
    assert m.mean_seconds == 1.375  # (2+2+2+1+1+2+1+0) / 8


def test_values_are_none_when_there_is_nothing_to_divide_by() -> None:
    (m,) = summarize(_scores("B0", [(ANSWER_Q, [RIGHT])]))
    assert m.refusal_accuracy is None  # 거절해야 하는 질문이 없음
    assert m.consistency is None  # 한 번씩만 실행함
    assert m.answer_accuracy == 1.0 and m.wrong_answer_rate == 0.0


def test_systems_are_summarized_separately_in_first_seen_order() -> None:
    scores = _scores("B1", [(ANSWER_Q, [RIGHT])]) + _scores("B0", [(ANSWER_Q, [WRONG])])
    b1, b0 = summarize(scores)
    assert (b1.system, b1.wrong_answer_rate) == ("B1", 0.0)
    assert (b0.system, b0.wrong_answer_rate) == ("B0", 1.0)
