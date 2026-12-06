"""오류 주입(Judge 평가). 규칙과 표는 DB 없이, 백엔드를 거치는 것은 평가용 DB로 확인한다."""

import json
from pathlib import Path

import pytest

from eval_harness import Outcome, Question, load_questions, run
from eval_harness.injection import (
    DEFAULT_CASES,
    LABELS,
    NONE,
    OPERATORS,
    Case,
    InjectedSystem,
    ScriptedInterpreter,
    candidates,
    case_questions,
    injection_report,
    load_cases,
)
from eval_harness.runner import question_id_of, session_id_for

EVAL_V1 = Path(__file__).resolve().parents[1] / "questions" / "eval-v1.yaml"
YEAR = {"kind": "year", "year": 2019}
COUNT = {"metrics": ["accident_count"], "time_expression": YEAR, "time_dimension": "accident_month"}
AMOUNT = {
    "metrics": ["paid_amount_sum"],
    "time_expression": YEAR,
    "time_dimension": "payment_month",
}


def _wrongs(name: str, intent: dict) -> list[dict]:
    return [wrong for _, wrong in OPERATORS[name][1](intent)]


def test_each_rule_changes_exactly_one_part_of_the_interpretation() -> None:
    assert _wrongs("metric", COUNT) == [{**COUNT, "metrics": ["claim_count"]}]
    assert _wrongs("metric", AMOUNT) == []  # 지급액에는 헷갈릴 짝이 없다
    assert _wrongs("role_added", COUNT) == [
        {**COUNT, "role": "insured"},
        {**COUNT, "role": "victim"},
    ]
    insured = {**COUNT, "role": "insured"}
    assert _wrongs("role_added", insured) == []
    assert _wrongs("role_removed", insured) == [{**COUNT, "role": None}]
    assert _wrongs("role_swapped", insured) == [{**COUNT, "role": "victim"}]
    assert _wrongs("time_basis", AMOUNT) == [
        {**AMOUNT, "time_dimension": "accident_month", "group_by": []}
    ]
    assert _wrongs("time_basis", COUNT) == []  # 건수는 사고월 기준만 쓸 수 있다
    assert _wrongs("grouping", COUNT) == [{**COUNT, "group_by": ["accident_month"]}]
    monthly = {**COUNT, "group_by": ["accident_month"]}
    assert _wrongs("grouping", monthly) == [{**COUNT, "group_by": []}]


def test_grouping_rule_skips_questions_about_a_single_month() -> None:
    # 한 달이면 합계와 월별의 값이 같다. 월 표시만 달라서 틀린 답이 아니므로 사례로 만들지 않는다.
    one_month = {**COUNT, "time_expression": {"kind": "month", "month": "2019-12"}}
    assert _wrongs("grouping", one_month) == []
    assert _wrongs("grouping", {**one_month, "group_by": ["accident_month"]}) == []
    several = {"kind": "range", "start": "2018-07", "end": "2020-06"}
    assert len(_wrongs("grouping", {**COUNT, "time_expression": several})) == 1


def test_period_rule_moves_the_period_inside_the_data_range() -> None:
    def wrong_time(time: dict) -> dict:
        (wrong,) = _wrongs("period", {**COUNT, "time_expression": time})
        return wrong["time_expression"]

    assert wrong_time(YEAR) == {"kind": "range", "start": "2018-07", "end": "2019-06"}
    assert wrong_time({"kind": "month", "month": "2019-12"}) == {
        "kind": "month",
        "month": "2020-01",
    }
    assert wrong_time({"kind": "range", "start": "2018-07", "end": "2020-06"}) == {
        "kind": "range",
        "start": "2018-07",
        "end": "2019-12",
    }


def test_candidates_have_unique_ids_that_fit_a_question_id() -> None:
    cases = candidates({"a07": COUNT, "a01": AMOUNT})
    ids = [case.id for case in cases]
    assert len(set(ids)) == len(ids) and all(len(i) <= 32 for i in ids)
    assert "a07-metric" in ids and "a07-role_added-insured" in ids and "a01-time_basis" in ids
    assert {case.operator for case in cases} <= set(OPERATORS)


def test_question_id_is_recovered_from_the_session_id() -> None:
    # 사례 id에는 하이픈과 밑줄이 들어간다. 시스템 이름과 run_id에는 하이픈이 없다.
    for question_id in ("a07-metric", "a07-role_added-insured", "a-r1", "a01"):
        assert question_id_of(session_id_for("B2", "ab12cd", question_id, 3)) == question_id


def test_scripted_interpreter_gives_the_wrong_reading_first_and_the_right_one_on_retry() -> None:
    pytest.importorskip("semantic_layer")
    script = ScriptedInterpreter({"사고는 몇 건이야?": COUNT, "앞 질문": AMOUNT})
    script.active = ("사고는 몇 건이야?", {**COUNT, "metrics": ["claim_count"]})

    def ask(question: str, feedback: list[str]):
        return script("", json.dumps({"question": question, "feedback": feedback}))

    assert ask("사고는 몇 건이야?", []).metrics == ["claim_count"]  # 첫 해석: 틀린 해석
    assert ask("사고는 몇 건이야?", ["지표가 다릅니다"]).metrics == ["accident_count"]  # 재해석
    assert ask("앞 질문", []).metrics == ["paid_amount_sum"]  # 다른 질문에는 넣지 않는다
    assert script.served == ["wrong", "correct", "correct"]
    script.active = None
    assert ask("사고는 몇 건이야?", []).metrics == ["accident_count"]


class _FakeBackend:
    """질문에 정해 둔 결과를 돌려주고, 그때 해석기에 걸려 있던 사례를 기록한다."""

    name = "B2"

    def __init__(self, script: ScriptedInterpreter) -> None:
        self.script = script
        self.seen: list[tuple[str, object]] = []

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        self.seen.append((question, self.script.active))
        return Outcome(status="ANSWER", rows=[[1]], detail={"judge": []})


def test_injected_system_arms_the_script_only_for_the_main_question_of_the_case() -> None:
    follow_up = Question(
        id="a15",
        question="그럼 사고는?",
        target="9000601",
        expected_status="ANSWER",
        expected_rows=[[1]],
        setup=["청구는 몇 건이야?"],
    )
    wrong = {**COUNT, "metrics": ["claim_count"]}
    cases = [
        Case(id="a15-metric", question="a15", operator="metric", wrong=wrong),
        Case(id="a15-none", question="a15", operator=NONE),
    ]
    script = ScriptedInterpreter({})
    backend = _FakeBackend(script)
    system = InjectedSystem(backend, script, cases, {"a15": follow_up})

    results = run([system], case_questions(cases, {"a15": follow_up}), repeats=1, run_id="t1")

    assert backend.seen == [
        ("청구는 몇 건이야?", None),  # 앞 질문에는 넣지 않는다
        ("그럼 사고는?", ("그럼 사고는?", wrong)),
        ("청구는 몇 건이야?", None),
        ("그럼 사고는?", None),  # 대조 사례
    ]
    assert [r.outcome.detail["operator"] for r in results] == ["metric", NONE]
    assert [r.score.question_id for r in results] == ["a15-metric", "a15-none"]


def _result(system: str, case_id: str, operator: str, verdict_rows, judge=()):
    question = Question(
        id=case_id, question="질문", target="1", expected_status="ANSWER", expected_rows=[[1]]
    )

    class One:
        name = system

        def ask(self, session_id, text, target):
            status = "CLARIFY" if verdict_rows is None else "ANSWER"
            detail = {"operator": operator, "judge": [{"action": a} for a in judge]}
            return Outcome(status=status, rows=verdict_rows or [], detail=detail)

    return run([One()], [question], repeats=1, run_id="t1")[0]


def test_report_counts_by_system_and_injected_error() -> None:
    results = [
        _result("B1", "a07-metric", "metric", [[9]]),
        _result("B1", "a07-none", NONE, [[1]]),
        _result("B2", "a07-metric", "metric", [[1]], judge=["RETRY", "PASS"]),  # 잡아서 고침
        _result("B2", "a09-metric", "metric", [[9]], judge=["PASS"]),  # 못 잡음
        _result("B2", "a12-period", "period", None, judge=["CLARIFY"]),  # 잡았지만 되물음
        _result("B2", "a07-none", NONE, [[1]], judge=["PASS"]),
    ]
    report = injection_report(results)

    assert f"| B1 | {LABELS['metric']} | 1 | 1 | 0 | 0 | 0 |" in report
    assert f"| B2 | {LABELS['metric']} | 2 | 1 | 1 | 0 | 0 |" in report
    assert f"| B2 | {LABELS['period']} | 1 | 0 | 0 | 1 | 0 |" in report
    assert "- B1: 틀린 해석을 넣은 실행 1번 중 틀린 답 1번, 막은 것 0번" in report
    assert "- B2: 틀린 해석을 넣은 실행 3번 중 틀린 답 1번, 막은 것 2번" in report
    assert "  - Judge의 첫 판정: CLARIFY 1번, PASS 1번, RETRY 1번" in report
    assert "- B2: 올바른 해석 1번 중 맞는 답 1번\n  - Judge의 첫 판정: PASS 1번" in report
    assert "- a09-metric: 1번" in report and "- a07-metric" not in report


def test_case_file_is_consistent_with_the_question_file() -> None:
    file = load_cases(DEFAULT_CASES)
    questions = {q.id: q for q in load_questions(EVAL_V1)}
    answer_ids = [q.id for q in questions.values() if q.expected_rows is not None]
    assert list(file.intents) == answer_ids  # 답해야 하는 질문마다 올바른 해석이 하나씩 있다

    ids = [case.id for case in file.cases]
    assert len(set(ids)) == len(ids)
    by_id = {c.id: c for c in candidates(file.intents)}
    for case in file.cases:
        if case.operator == NONE:
            assert case.wrong is None
        else:
            # 파일의 사례는 규칙이 만든 것 그대로다 (손으로 고치지 않았다).
            assert case.wrong == by_id[case.id].wrong and case.wrong != file.intents[case.question]
    texts = {questions[i].question for i in file.intents}
    controls = [c for c in file.cases if c.operator == NONE]
    assert {questions[c.question].question for c in controls} == texts  # 문장마다 대조 하나
    assert len(file.cases) - len(controls) >= 30
    case_questions(file.cases, questions)  # 채점할 수 있는 질문으로 바뀐다


def test_no_case_changes_the_grouping_of_a_single_month_question() -> None:
    file = load_cases(DEFAULT_CASES)
    for case in file.cases:
        if case.operator == "grouping":
            assert file.intents[case.question]["time_expression"]["kind"] != "month", case.id


def test_injected_system_assembles_and_leaves_the_environment_as_it_was(monkeypatch) -> None:
    """실제 엔진으로 조립만 한다 (DB 접속 없음).

    백엔드는 QueryService를 만들 때 허용 범위 안전장치(#43)를 확인한다. 조립하는 동안만 모의 DB
    확인용이라고 밝히고, 끝나면 환경변수를 원래대로 돌려야 한다.
    """
    pytest.importorskip("query_service")
    config = pytest.importorskip("nl2sql_core.config")
    import os

    from eval_harness.injection import InjectionFile, injected_system

    # 엔진은 만들 때 DB 접속 설정을 읽는다 (접속은 하지 않는다). 쓰이지 않는 값을 넣는다.
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", "test-not-used")
    monkeypatch.delenv("QUERY_SERVICE_ALLOW_MOCK_SCOPE", raising=False)
    config.get_settings.cache_clear()
    question = Question(
        id="a07", question="몇 건이야?", expected_status="ANSWER", expected_rows=[[1]]
    )
    file = InjectionFile(
        intents={"a07": COUNT}, cases=[Case(id="a07-none", question="a07", operator=NONE)]
    )
    try:
        system = injected_system("B1", judge=None, file=file, questions={"a07": question})
        assert system.name == "B1"
    finally:
        config.get_settings.cache_clear()  # 위에서 넣은 값이 다른 테스트에 남지 않게 한다
    assert "QUERY_SERVICE_ALLOW_MOCK_SCOPE" not in os.environ


# ---------------------------------------------------------------- 실제 백엔드 + 평가용 DB


def _judge_service(decide):
    from query_service.judge import JudgeService
    from query_service.judge.models import JudgeVerdict

    seen: list = []

    def judge(request):
        seen.append(request)
        if decide(request, seen):
            return JudgeVerdict(verdict="PASS", reason="질문과 같습니다")
        return JudgeVerdict(verdict="RETRY", error_types=["METRIC_CONFUSION"], reason="다릅니다")

    return JudgeService(judge), seen


@pytest.mark.db
def test_injected_cases_through_the_real_backend_and_engine(monkeypatch) -> None:
    """평가용 DB가 떠 있을 때만 돈다. Claude는 부르지 않고 Judge 자리에 가짜를 넣는다."""
    pytest.importorskip("query_service")
    pytest.importorskip("nl2sql_core")
    psycopg = pytest.importorskip("psycopg")
    import os

    from nl2sql_core.config import get_settings

    from eval_harness.gold import AGENT_ENV, _dotenv, dsn_from_env
    from eval_harness.injection import generate, injected_system

    try:
        psycopg.connect(dsn_from_env()).close()
    except (ValueError, psycopg.OperationalError) as error:
        pytest.skip(f"평가용 DB에 접속할 수 없습니다 ({type(error).__name__})")
    for key, value in _dotenv(AGENT_ENV).items():
        if key.startswith("POSTGRES_") and key not in os.environ:
            monkeypatch.setenv(key, value)
    get_settings.cache_clear()

    file = load_cases(DEFAULT_CASES)
    questions = {q.id: q for q in load_questions(EVAL_V1)}
    case_qs = case_questions(file.cases, questions)
    operator = {case.id: case.operator for case in file.cases}

    # 파일의 사례는 지금 규칙과 데이터로 다시 만든 것과 같다.
    assert [c.model_dump() for c in generate(file.intents, questions)] == [
        c.model_dump() for c in file.cases
    ]

    def verdicts(judge) -> dict[str, str]:
        system = injected_system("B2", judge=judge, file=file, questions=questions)
        results = run([system], case_qs, repeats=1, run_id="t1")
        return {r.score.question_id: r.score.verdict for r in results}

    # Judge가 없으면: 틀린 해석은 모두 틀린 답, 올바른 해석은 모두 맞는 답.
    without = verdicts(None)
    assert {v for i, v in without.items() if operator[i] != NONE} == {"wrong_answer"}
    assert {v for i, v in without.items() if operator[i] == NONE} == {"correct_answer"}

    # Judge가 전부 통과시키면 Judge가 없을 때와 같다.
    pass_all, _ = _judge_service(lambda request, seen: True)
    assert verdicts(pass_all) == without

    # Judge가 틀린 해석만 RETRY로 잡으면: 재해석으로 모두 맞는 답이 된다.
    correct_irs = set()
    capture, seen = _judge_service(lambda request, seen: True)
    control_ids = [i for i in operator if operator[i] == NONE]
    system = injected_system("B2", judge=capture, file=file, questions=questions)
    run([system], [q for q in case_qs if q.id in control_ids], repeats=1, run_id="t2")
    for request in seen:  # 올바른 해석이 Judge에 어떤 모양으로 가는지 모은다
        correct_irs.add((request.question, request.query_ir.model_dump_json(exclude={"subject"})))
    assert all('"subject"' not in ir for _, ir in correct_irs)

    def is_correct(request, _seen) -> bool:
        key = (request.question, request.query_ir.model_dump_json(exclude={"subject"}))
        return key in correct_irs

    perfect, _ = _judge_service(is_correct)
    assert set(verdicts(perfect).values()) == {"correct_answer"}
    get_settings.cache_clear()
