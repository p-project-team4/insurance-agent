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
    results = run([system], [ANSWER_Q], repeats=3, run_id="t1")

    assert [r.score.repeat for r in results] == [1, 2, 3]
    assert {r.score.verdict for r in results} == {"correct_answer"}
    sessions = [call[0] for call in system.calls]
    assert sessions == ["B1-t1-a-r1", "B1-t1-a-r2", "B1-t1-a-r3"]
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
    results = run([system], [FOLLOW_UP_Q], repeats=1, run_id="t1")

    assert system.calls == [
        ("B2-t1-f-r1", "청구는 몇 건이야?", "9000601"),
        ("B2-t1-f-r1", "그럼 사고는?", "9000601"),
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


def test_setup_error_stops_the_run_without_asking_the_follow_up() -> None:
    # 앞 질문이 예외 대신 ERROR 결과를 돌려준 경우. 후속 질문이 정답을 내도 맞는 답으로 세지 않는다.
    system = FakeSystem(
        "B2",
        {
            "청구는 몇 건이야?": Outcome(status="ERROR", detail={"error": "Timeout"}),
            "그럼 사고는?": Outcome(status="ANSWER", rows=[[1]]),
        },
    )
    (result,) = run([system], [FOLLOW_UP_Q], repeats=1, run_id="t1")

    assert [call[1] for call in system.calls] == ["청구는 몇 건이야?"]
    assert result.score.verdict == "error"
    assert result.outcome.detail == {"error": "Timeout", "failed_at": "setup"}


def test_each_run_call_uses_new_session_ids() -> None:
    system = FakeSystem("B1", {"몇 건이야?": Outcome(status="ANSWER", rows=[[3]])})
    run([system], [ANSWER_Q], repeats=1)
    run([system], [ANSWER_Q], repeats=1)

    first, second = (call[0] for call in system.calls)
    assert first != second  # 같은 시스템 객체로 다시 실행해도 이전 대화를 이어받지 않는다
    assert SESSION.match(first) and SESSION.match(second)


def test_longest_session_id_fits_the_backend_limit() -> None:
    question = Question(id="q" * 32, question="질문", expected_status="BLOCK")
    system = FakeSystem("B" * 12, {"질문": Outcome(status="BLOCK")})
    run([system], [question], repeats=1, run_id="r" * 8)
    assert len(system.calls[0][0]) <= 64 and SESSION.match(system.calls[0][0])


def test_bad_arguments_are_rejected() -> None:
    system = FakeSystem("B1", {})
    with pytest.raises(ValueError, match="repeats"):
        run([system], [ANSWER_Q], repeats=0)
    with pytest.raises(ValueError, match="repeats"):
        run([system], [ANSWER_Q], repeats=1000)
    with pytest.raises(ValueError, match="run_id"):
        run([system], [ANSWER_Q], run_id="run-1")
    with pytest.raises(ValueError, match="시스템 이름"):
        run([FakeSystem("B 1", {})], [ANSWER_Q])
    with pytest.raises(ValueError, match="겹칩니다"):
        run([system, FakeSystem("B1", {})], [ANSWER_Q])


def test_a_trailing_newline_is_rejected_before_asking() -> None:
    # 끝에 줄바꿈이 붙은 값이 session_id에 들어가면 backend의 session_id 형식에 맞지 않는다.
    system = FakeSystem("B1", {})
    with pytest.raises(ValueError, match="run_id"):
        run([system], [ANSWER_Q], run_id="t1\n")
    newline_name = FakeSystem("B1\n", {})
    with pytest.raises(ValueError, match="시스템 이름"):
        run([newline_name], [ANSWER_Q], run_id="t1")
    assert system.calls == [] and newline_name.calls == []


def test_a_hyphen_in_the_system_name_is_rejected() -> None:
    # 하이픈을 허용하면 시스템 p-x-y와 질문 s, 시스템 p와 질문 y-x-s가 같은 session_id가 된다.
    with pytest.raises(ValueError, match="시스템 이름"):
        run([FakeSystem("p-x-y", {})], [ANSWER_Q], run_id="x")


def test_different_runs_never_share_a_session_id() -> None:
    outcome = Outcome(status="BLOCK")
    ids = ["y-x-s", "s", "x-s", "a-r1", "a", "a_b"]  # 질문 id에는 하이픈을 쓸 수 있다
    questions = [Question(id=i, question="질문", expected_status="BLOCK") for i in ids]
    systems = [FakeSystem(name, {"질문": outcome}) for name in ("p", "p_x", "x")]
    run(systems, questions, repeats=2, run_id="x")

    sessions = [call[0] for system in systems for call in system.calls]
    assert len(sessions) == 3 * 6 * 2
    assert len(set(sessions)) == len(sessions)
    assert all(SESSION.match(s) for s in sessions)
