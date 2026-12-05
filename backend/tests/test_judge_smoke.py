"""Judge smoke 사례와 출력 검사. 실제 Claude는 부르지 않고 가짜 judge를 넣는다."""

from __future__ import annotations

from typing import get_args

import pytest
from semantic_layer.service import INSURANCE_CATALOG, load_catalog

from query_service.judge import ErrorType, JudgeRequest, JudgeVerdict, smoke
from query_service.judge.smoke import CASES, Case, report, run


def expected_verdict(case: Case) -> JudgeVerdict:
    if case.expected == "PASS":
        return JudgeVerdict(verdict="PASS", reason="질문과 같습니다.")
    if case.expected == "RETRY":
        return JudgeVerdict(
            verdict="RETRY", error_types=[case.expected_error], reason="질문과 다릅니다."
        )
    return JudgeVerdict(verdict="CLARIFY", reason="어느 쪽인가요?", clarify_options=["가", "나"])


def perfect_judge(request: JudgeRequest) -> JudgeVerdict:
    """사례마다 기대한 판정을 그대로 돌려주는 가짜 judge."""
    case = next(c for c in CASES if c.question == request.question)
    return expected_verdict(case)


def test_cases_cover_every_verdict_and_error_type() -> None:
    assert {c.expected for c in CASES} == {"PASS", "RETRY", "CLARIFY"}
    retry_errors = {c.expected_error for c in CASES if c.expected == "RETRY"}
    assert retry_errors == set(get_args(ErrorType))


def test_case_irs_pass_catalog_rules() -> None:
    """오류 사례의 IR도 보험 카탈로그 규칙으로는 문제가 없다. 그래서 Judge가 잡아야 한다."""
    catalog = load_catalog(INSURANCE_CATALOG)
    irs = [ir for c in CASES for ir in (c.query_ir, c.previous_ir) if ir is not None]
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
