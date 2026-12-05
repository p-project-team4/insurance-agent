import re

import pytest

from eval_harness import Outcome, Question, run

SESSION = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # backend QueryRequest.session_id 형식

ANSWER_Q = Question(
    id="a", question="몇 건이야?", target="9000601", expected_status="ANSWER", expected_rows=[[3]]
)
FOLLOW_UP_Q = Question(
    id="f",
    question="그럼 사고는?",
    target="9000601",
    expected_status="ANSWER",
    expected_rows=[[1]],
    setup=["청구는 몇 건이야?"],
)


class FakeSystem:
    def __init__(self, name: str, answers: dict[str, Outcome]) -> None:
        self.name = name
        self.answers = answers
        self.calls: list[tuple[str, str, str | None]] = []

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        self.calls.append((session_id, question, target))
        return self.answers[question]


class BrokenSystem:
    name = "B0"

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        raise RuntimeError("host=10.0.0.1 password=secret")


def test_each_question_runs_repeats_times_in_new_sessions() -> None:
    system = FakeSystem("B1", {"몇 건이야?": Outcome(status="ANSWER", rows=[[3]])})
    results = run([system], [ANSWER_Q], repeats=3)

    assert [r.score.repeat for r in results] == [1, 2, 3]
    assert {r.score.verdict for r in results} == {"correct_answer"}
    sessions = [call[0] for call in system.calls]
    assert sessions == ["B1-a-r1", "B1-a-r2", "B1-a-r3"]
    assert all(SESSION.match(s) for s in sessions)
    assert {call[2] for call in system.calls} == {"9000601"}


def test_setup_questions_are_asked_first_in_the_same_session() -> None:
    system = FakeSystem(
        "B2",
        {
            "청구는 몇 건이야?": Outcome(status="ANSWER", rows=[[3]]),
            "그럼 사고는?": Outcome(status="ANSWER", rows=[[1]]),
        },
    )
    results = run([system], [FOLLOW_UP_Q], repeats=1)

    assert system.calls == [
        ("B2-f-r1", "청구는 몇 건이야?", "9000601"),
        ("B2-f-r1", "그럼 사고는?", "9000601"),
    ]
    assert len(results) == 1 and results[0].score.verdict == "correct_answer"


def test_exception_becomes_error_without_the_message_and_run_continues() -> None:
    good = FakeSystem("B1", {"몇 건이야?": Outcome(status="ANSWER", rows=[[3]])})
    results = run([BrokenSystem(), good], [ANSWER_Q], repeats=2)

    broken = [r for r in results if r.score.system == "B0"]
    assert [r.score.verdict for r in broken] == ["error", "error"]
    assert broken[0].outcome.detail == {"error": "RuntimeError"}
    assert "secret" not in broken[0].outcome.model_dump_json()
    assert [r.score.verdict for r in results if r.score.system == "B1"] == ["correct_answer"] * 2


def test_seconds_are_measured_when_the_system_does_not_report_them() -> None:
    ticks = iter([10.0, 10.0, 12.5])
    system = FakeSystem("B1", {"몇 건이야?": Outcome(status="ANSWER", rows=[[3]])})
    results = run([system], [ANSWER_Q], repeats=1, clock=lambda: next(ticks))
    assert results[0].score.seconds == 2.5

    reported = FakeSystem("B1", {"몇 건이야?": Outcome(status="ANSWER", rows=[[3]], seconds=0.7)})
    assert run([reported], [ANSWER_Q], repeats=1)[0].score.seconds == 0.7


def test_bad_arguments_are_rejected() -> None:
    system = FakeSystem("B1", {})
    with pytest.raises(ValueError, match="repeats"):
        run([system], [ANSWER_Q], repeats=0)
    with pytest.raises(ValueError, match="시스템 이름"):
        run([FakeSystem("B 1", {})], [ANSWER_Q])
    with pytest.raises(ValueError, match="겹칩니다"):
        run([system, FakeSystem("B1", {})], [ANSWER_Q])
