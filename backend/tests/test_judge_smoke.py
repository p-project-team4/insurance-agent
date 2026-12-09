"""Judge smoke 사례와 출력 검사. 실제 Claude는 부르지 않고 가짜 judge를 넣는다."""

from __future__ import annotations

import json
from typing import get_args

import pytest
from semantic_layer.service import INSURANCE_CATALOG, load_catalog

from query_service.judge import ErrorType, JudgeRequest, JudgeVerdict, smoke
from query_service.judge.smoke import CASE_SETS, CASES, TIME_BASIS_CASES, Case, report, run, tally

ALL_CASES = CASE_SETS["all"]


def time_basis_case(question: str, date_type: str = "accident_month") -> Case:
    [case] = [
        c
        for c in TIME_BASIS_CASES
        if c.question == question and c.query_ir.period.date_type == date_type
    ]
    return case


SEPTEMBER = time_basis_case("2018년 9월 보험금 청구는 몇 건이야?")
RECEIVED = time_basis_case("2018년 9월에 접수된 보험금 청구는 몇 건이야?")


def expected_verdict(case: Case) -> JudgeVerdict:
    if case.expected == "PASS":
        return JudgeVerdict(verdict="PASS", reason="질문과 같습니다.")
    if case.expected == "RETRY":
        return JudgeVerdict(
            verdict="RETRY", error_types=[case.expected_error], reason="질문과 다릅니다."
        )
    return JudgeVerdict(verdict="CLARIFY", reason="어느 쪽인가요?", clarify_options=["가", "나"])


def case_of(request: JudgeRequest) -> Case:
    """요청이 어느 사례인지. 같은 질문에 IR만 다른 사례가 있어서 IR까지 본다."""
    return next(
        c for c in ALL_CASES if c.question == request.question and c.query_ir == request.query_ir
    )


def perfect_judge(request: JudgeRequest) -> JudgeVerdict:
    """사례마다 기대한 판정을 그대로 돌려주는 가짜 judge."""
    return expected_verdict(case_of(request))


def test_cases_cover_every_verdict_and_error_type() -> None:
    assert {c.expected for c in CASES} == {"PASS", "RETRY", "CLARIFY"}
    retry_errors = {c.expected_error for c in CASES if c.expected == "RETRY"}
    assert retry_errors == set(get_args(ErrorType))


def test_case_irs_pass_catalog_rules() -> None:
    """오류 사례의 IR도 보험 카탈로그 규칙으로는 문제가 없다. 그래서 Judge가 잡아야 한다."""
    catalog = load_catalog(INSURANCE_CATALOG)
    irs = [ir for c in ALL_CASES for ir in (c.query_ir, c.previous_ir) if ir is not None]
    for ir in irs:
        [metric_id] = ir.metrics
        metric = catalog.metrics[metric_id]
        assert ir.period is not None  # 카탈로그 규칙: 조회 기간 필수
        assert ir.period.date_type in metric.allowed_filters
        assert set(ir.group_by) <= set(metric.allowed_group_by)


def test_run_and_report_when_all_match() -> None:
    outcomes = run(perfect_judge)
    assert all(o.verdict_ok for o in outcomes)
    text = report(outcomes)
    assert text.endswith(f"판정 일치 {len(CASES)}/{len(CASES)}, 오류 종류 일치 5/5")
    assert "CLARIFY (CLARIFY_AMBIGUOUS_IR)" in text and "선택지: 가 / 나" in text
    assert "RETRY (JUDGE_FILTER_MISSING)" in text


def test_failed_judgment_is_reported_not_passed() -> None:
    outcomes = run(lambda request: None)
    assert not any(o.verdict_ok for o in outcomes)
    text = report(outcomes)
    assert "판정 실패" in text and "ABSTAIN (ABSTAIN_JUDGE_FAILED)" in text
    assert text.endswith(f"판정 일치 0/{len(CASES)}, 오류 종류 일치 0/5")


def test_different_error_type_is_marked() -> None:
    def judge(request: JudgeRequest) -> JudgeVerdict:
        verdict = perfect_judge(request)
        if verdict.error_types == ["METRIC_CONFUSION"]:
            return verdict.model_copy(update={"error_types": ["AGGREGATION_ERROR"]})
        return verdict

    outcomes = run(judge)
    assert all(o.verdict_ok for o in outcomes)  # 판정(RETRY)은 맞다
    text = report(outcomes)
    assert "판정 일치, 오류 종류 다름" in text
    assert text.endswith(f"판정 일치 {len(CASES)}/{len(CASES)}, 오류 종류 일치 4/5")


@pytest.mark.parametrize(("judge", "exit_code"), [(perfect_judge, None), (lambda r: None, 1)])
def test_main_exit_code(monkeypatch, capsys, judge, exit_code) -> None:
    created: dict = {}

    def fake_claude_judge(model: str, *, mock_data_only: bool = False):
        created.update(model=model, mock_data_only=mock_data_only)
        return judge

    monkeypatch.setattr(smoke, "claude_judge", fake_claude_judge)
    monkeypatch.setattr("sys.argv", ["smoke", "--model", "test-model"])
    if exit_code is None:
        smoke.main()
    else:
        with pytest.raises(SystemExit) as stopped:
            smoke.main()
        assert stopped.value.code == exit_code
    assert created == {"model": "test-model", "mock_data_only": True}
    assert "판정 일치" in capsys.readouterr().out


# ---------------------------------------------------------------- 기간 기준 사례와 반복 (#72)


def test_time_basis_cases_have_right_and_wrong_interpretations() -> None:
    right = [c for c in TIME_BASIS_CASES if c.expected == "PASS"]
    wrong = [c for c in TIME_BASIS_CASES if c.expected != "PASS"]
    assert len(right) == 6 and len(wrong) == 4
    assert {(c.expected, c.expected_error) for c in wrong} == {("RETRY", "TIME_BASIS_CONFUSION")}
    # #72의 사례: 기간과 지표 이름만 있는 질문을 청구 건수의 기본 기준(사고월)으로 해석했다.
    assert SEPTEMBER.expected == "PASS" and SEPTEMBER.query_ir.metrics == ["claim_count"]
    # 청구한 때를 직접 말한 질문을 사고월로 바꿔 넣은 해석은 잡아야 한다.
    assert RECEIVED.expected == "RETRY" and RECEIVED.query_ir == SEPTEMBER.query_ir
    # 같은 질문에 기준만 다른 해석이 한 쌍 있다. 하나는 통과하고 하나는 잡혀야 한다.
    [same_question] = {c.question for c in right} & {c.question for c in wrong}
    pair = [c for c in TIME_BASIS_CASES if c.question == same_question]
    assert {c.query_ir.period.date_type for c in pair} == {"accident_month", "payment_month"}


def test_case_sets() -> None:
    assert CASE_SETS["basic"] is CASES and CASE_SETS["time_basis"] is TIME_BASIS_CASES
    # 두 묶음에 같이 든 사례('지급 기준을 물었는데 사고월')는 한 번만 넣는다.
    assert len(ALL_CASES) == len(CASES) + len(TIME_BASIS_CASES) - 1
    assert len({c.name for c in ALL_CASES}) == len(ALL_CASES)


def test_tally_counts_false_alarms_and_misses() -> None:
    calls: list[str] = []

    def judge(request: JudgeRequest) -> JudgeVerdict | None:
        case = case_of(request)
        calls.append(case.name)
        nth = calls.count(case.name)
        if case is SEPTEMBER and nth == 1:  # 맞는 해석을 한 번 막는다
            return JudgeVerdict(
                verdict="RETRY", error_types=["TIME_BASIS_CONFUSION"], reason="기준이 다릅니다."
            )
        if case is RECEIVED and nth == 2:  # 틀린 해석을 한 번 통과시킨다
            return JudgeVerdict(verdict="PASS", reason="질문과 같습니다.")
        if case is RECEIVED and nth == 3:  # 한 번은 판정하지 못한다
            return None
        return perfect_judge(request)

    outcomes = run(judge, TIME_BASIS_CASES, repeats=3)

    assert len(outcomes) == 30
    text = tally(outcomes)
    assert "  판정: PASS 2/3, RETRY (TIME_BASIS_CONFUSION) 1/3" in text
    assert "  판정: RETRY (TIME_BASIS_CONFUSION) 1/3, PASS 1/3, 판정 실패 1/3" in text
    assert "통과해야 하는 사례 18번: 통과 17, 잘못 막음(오탐) 1, 판정 실패 0" in text
    assert "잡아야 하는 사례 12번: 잡음 10, 놓침(미탐) 1, 판정 실패 1" in text
    assert text.endswith("판정 일치 27/30")


def test_main_with_repeats_prints_the_tally_and_writes_records(
    monkeypatch, capsys, tmp_path
) -> None:
    out = tmp_path / "results" / "judge.json"
    monkeypatch.setattr(smoke, "claude_judge", lambda model, *, mock_data_only=False: perfect_judge)
    monkeypatch.setattr(
        "sys.argv",
        [
            "smoke",
            "--model",
            "test-model",
            "--cases",
            "time_basis",
            "--repeats",
            "2",
            "--out",
            str(out),
        ],
    )

    smoke.main()

    printed = capsys.readouterr().out
    assert "통과해야 하는 사례 12번: 통과 12, 잘못 막음(오탐) 0, 판정 실패 0" in printed
    assert "잡아야 하는 사례 8번: 잡음 8, 놓침(미탐) 0, 판정 실패 0" in printed
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["model"] == "test-model" and len(saved["outcomes"]) == 20
    assert saved["outcomes"][0] == {
        "case": TIME_BASIS_CASES[0].name,
        "question": "2018년 9월 보험금 청구는 몇 건이야?",
        "expected": "PASS",
        "verdict": "PASS",
        "error_types": [],
        "reason": "질문과 같습니다.",
        "seconds": saved["outcomes"][0]["seconds"],
    }


def test_main_rejects_zero_repeats(monkeypatch) -> None:
    monkeypatch.setattr("sys.argv", ["smoke", "--model", "test-model", "--repeats", "0"])
    with pytest.raises(SystemExit) as stopped:
        smoke.main()
    assert stopped.value.code == 2
