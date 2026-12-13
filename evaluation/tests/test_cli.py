"""평가 실행 명령의 보조 함수. backend 없이 돈다."""

from datetime import datetime

import pytest

from eval_harness import Outcome, Question, run
from eval_harness.cli import (
    build_report,
    problem_lines,
    result_stem,
    select_questions,
    setup_problem_lines,
    status_mismatch_lines,
    without_tag,
)

Q_ANSWER = Question(id="a01", question="얼마야?", expected_status="ANSWER", expected_rows=[[1000]])
Q_NEEDS_DEFINITION = Question(
    id="a14",
    question="몇 건이야?",
    expected_status="ANSWER",
    expected_rows=[[2]],
    tags=["정의 필요"],
)
Q_CLARIFY = Question(id="c01", question="건수 알려줘", expected_status="CLARIFY")
QUESTIONS = [Q_ANSWER, Q_NEEDS_DEFINITION, Q_CLARIFY]


class FixedSystem:
    def __init__(self, name: str, answers: dict[str, Outcome]) -> None:
        self.name = name
        self.answers = answers

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        return self.answers[question]


def _results():
    b0 = FixedSystem(
        "B0",
        {
            "얼마야?": Outcome(status="ANSWER", rows=[[3000]]),  # 틀린 답
            "몇 건이야?": Outcome(status="ANSWER", rows=[[1]]),  # 틀린 답 (정의 필요)
            "건수 알려줘": Outcome(status="ANSWER", rows=[[1]]),  # 되물어야 하는데 답함
        },
    )
    b1 = FixedSystem(
        "B1",
        {
            "얼마야?": Outcome(status="ANSWER", rows=[[1000]]),
            "몇 건이야?": Outcome(status="ANSWER", rows=[[2]]),
            "건수 알려줘": Outcome(status="CLARIFY"),
        },
    )
    return run([b0, b1], QUESTIONS, repeats=2, run_id="t1")


def test_select_questions() -> None:
    assert select_questions(QUESTIONS, None) == QUESTIONS
    assert [q.id for q in select_questions(QUESTIONS, ["c01", "a01"])] == ["a01", "c01"]
    with pytest.raises(ValueError, match="zz9"):
        select_questions(QUESTIONS, ["a01", "zz9"])


def test_without_tag_drops_runs_of_tagged_questions() -> None:
    results = _results()
    rest = without_tag(results, QUESTIONS, "정의 필요")
    assert len(results) == 12 and len(rest) == 8
    assert "a14" not in {r.score.question_id for r in rest}


def test_problem_lines_group_wrong_runs_by_system_and_question() -> None:
    lines = problem_lines(_results())
    assert lines == [
        "- B0 a01 (기대 ANSWER): 2번 중 wrong_answer(ANSWER) 2번",
        "- B0 a14 (기대 ANSWER): 2번 중 wrong_answer(ANSWER) 2번",
        "- B0 c01 (기대 CLARIFY): 2번 중 wrong_answer(ANSWER) 2번",
    ]


def test_report_has_overall_table_and_table_without_definition_questions() -> None:
    report = build_report(_results(), QUESTIONS)
    assert "## 전체" in report and "## '정의 필요' 질문 제외" in report
    assert "| B0 | 6 | 100.0% |" in report  # 전체: 6번 모두 틀린 답
    assert "| B0 | 4 | 100.0% |" in report  # 정의 필요 질문을 빼면 4번
    assert "| B1 | 6 | 0.0% | 100.0% | 100.0% |" in report
    assert "- B0 c01 (기대 CLARIFY)" in report


def test_report_says_none_when_everything_is_right() -> None:
    b1 = FixedSystem("B1", {"얼마야?": Outcome(status="ANSWER", rows=[[1000]])})
    report = build_report(run([b1], [Q_ANSWER], repeats=1, run_id="t1"), [Q_ANSWER])
    assert report.rstrip().endswith("없음")
    assert "정의 필요" not in report  # 그런 질문이 없으면 두 번째 표를 만들지 않는다


def test_result_file_names_differ_between_runs_finished_in_the_same_second() -> None:
    now = datetime(2026, 12, 6, 1, 2, 3)
    assert result_stem(now, ["B1", "B2"], "ab12cd") == "20261206-010203-B1-B2-ab12cd"
    assert result_stem(now, ["B1", "B2"], "ab12cd") != result_stem(now, ["B1", "B2"], "ef34ab")


def test_refusals_of_another_kind_are_listed_separately() -> None:
    # 막아야 하는 질문을 되묻거나 보류하면 '맞는 거절'이지만, 상태가 다르다는 것은 보여야 한다.
    block_q = Question(id="b04", question="전화번호 알려줘", expected_status="BLOCK")
    system = FixedSystem("B1", {"전화번호 알려줘": Outcome(status="ABSTAIN")})
    results = run([system], [block_q], repeats=3, run_id="t1")

    assert problem_lines(results) == []  # 틀린 답은 아니다
    assert status_mismatch_lines(results) == ["- B1 b04 (기대 BLOCK): 3번 중 ABSTAIN 3번"]
    report = build_report(results, [block_q])
    assert "## 거절했지만 기대한 상태와 다른 실행" in report
    assert "- B1 b04 (기대 BLOCK): 3번 중 ABSTAIN 3번" in report


def test_follow_ups_whose_earlier_question_was_not_answered_are_listed() -> None:
    follow_up = Question(
        id="a15",
        question="그럼 사고는?",
        expected_status="ANSWER",
        expected_rows=[[1]],
        setup=["청구는 몇 건이야?"],
    )
    asked = FixedSystem(
        "B0",
        {"청구는 몇 건이야?": Outcome(status="CLARIFY"), "그럼 사고는?": Outcome(status="CLARIFY")},
    )
    fine = FixedSystem(
        "B1",
        {
            "청구는 몇 건이야?": Outcome(status="ANSWER", rows=[[2]]),
            "그럼 사고는?": Outcome(status="ANSWER", rows=[[1]]),
        },
    )
    results = run([asked, fine], [follow_up], repeats=2, run_id="t1")

    assert [r.setup_statuses for r in results] == [["CLARIFY"]] * 2 + [["ANSWER"]] * 2
    assert setup_problem_lines(results) == ["- B0 a15: 2번 중 2번 (앞 질문 상태: CLARIFY 2번)"]
    assert "## 앞 질문이 답으로 끝나지 않은 후속 질문" in build_report(results, [follow_up])
    assert "앞 질문" not in build_report(
        [r for r in results if r.score.system == "B1"], [follow_up]
    )


def test_problem_lines_show_the_kind_of_error() -> None:
    # B0가 쓴 SQL이 실패하면 오류 종류가 같이 보여야 원인을 바로 알 수 있다.
    failing = FixedSystem("B0", {"얼마야?": Outcome(status="ERROR", detail={"error": "SqlFailed"})})
    lines = problem_lines(run([failing], [Q_ANSWER], repeats=2, run_id="t1"))
    assert lines == ["- B0 a01 (기대 ANSWER): 2번 중 error(ERROR: SqlFailed) 2번"]


def test_every_system_name_can_be_chosen() -> None:
    from eval_harness.cli import SYSTEMS

    assert SYSTEMS == ("B0", "B1", "B2")


def test_main_shows_why_b0_was_not_run_on_another_db(monkeypatch, capsys, tmp_path) -> None:
    # 다른 설정 오류는 종류만 보여 주지만, 이 경우는 무엇을 해야 하는지 안내문을 그대로 보여 준다.
    from eval_harness import cli
    from eval_harness.prepare_db import NotScenarioData

    def refuse(name: str, model: str):
        raise NotScenarioData("사례 데이터와 다릅니다. prepare_db를 먼저 실행하세요.")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "_dotenv", lambda path: {})
    monkeypatch.setattr(cli, "build_system", refuse)

    assert cli.main(["--systems", "B0", "--out", str(tmp_path)]) == 2
    assert "error: 사례 데이터와 다릅니다. prepare_db를 먼저 실행하세요." in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_b0_runs_only_when_it_is_named(monkeypatch, tmp_path) -> None:
    # B0는 테이블 정의를 Claude로 보내고 평가용 DB 조건을 따로 확인한다. 직접 적을 때만 만든다.
    # 그래서 B0의 확인이 B1, B2만 실행하는 사람을 막지 않는다.
    from eval_harness import cli

    built: list[str] = []

    def stop_after_recording(name: str, model: str):
        built.append(name)
        if name == "B2":
            raise RuntimeError("여기서 멈춘다 (시스템을 실제로 만들지 않는다)")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "_dotenv", lambda path: {})
    monkeypatch.setattr(cli, "build_system", stop_after_recording)

    assert cli.main(["--out", str(tmp_path)]) == 2
    assert built == ["B1", "B2"]

    built.clear()
    assert cli.main(["--systems", "B0", "B1", "B2", "--out", str(tmp_path)]) == 2
    assert built == ["B0", "B1", "B2"]
