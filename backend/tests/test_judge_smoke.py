"""Judge smoke 사례와 출력 검사. 실제 Claude는 부르지 않고 가짜 judge를 넣는다."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import get_args

import pytest
from semantic_layer.service import INSURANCE_CATALOG, load_catalog

from query_service.judge import ErrorType, JudgeRequest, JudgeVerdict, claude_judge, smoke
from query_service.judge.smoke import (
    CASE_SETS,
    CASES,
    TIME_BASIS_CASES,
    Case,
    RecordingClient,
    ask,
    report,
    run,
    tally,
)

ALL_CASES = CASE_SETS["all"]


def time_basis_case(question: str, date_type: str = "accident_month") -> Case:
    [case] = [
        c
        for c in TIME_BASIS_CASES
        if c.question == question and c.query_ir.period.date_type == date_type
    ]
    return case


SEPTEMBER = time_basis_case("2018년 9월 보험금 청구는 몇 건이야?")  # 평가 a09와 같은 문장
NOVEMBER = time_basis_case("2019년 11월 보험금 청구는 몇 건이야?")  # 같은 표현, 평가에 없는 문장
RECEIVED = time_basis_case("2018년 9월에 접수된 보험금 청구는 몇 건이야?")


def expected_verdict(case: Case) -> JudgeVerdict:
    if case.expected == "PASS":
        return JudgeVerdict(verdict="PASS", reason="질문과 같습니다.")
    if case.expected == "RETRY":
        # 오류 종류를 정하지 않은 사례는 아무 종류나 하나 넣는다
        error_type = case.expected_error or "EXTRA_CONDITION"
        return JudgeVerdict(verdict="RETRY", error_types=[error_type], reason="질문과 다릅니다.")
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

    def fake_claude_judge(model: str, *, mock_data_only: bool = False, client=None):
        created.update(model=model, mock_data_only=mock_data_only)
        assert isinstance(client, RecordingClient)
        return judge

    monkeypatch.setattr(smoke, "_anthropic_client", lambda: object())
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


def test_time_basis_cases_cover_the_four_situations() -> None:
    right = [c for c in TIME_BASIS_CASES if c.expected == "PASS"]
    wrong = [c for c in TIME_BASIS_CASES if c.expected != "PASS"]
    assert len(right) == 10 and len(wrong) == 7
    assert {c.expected for c in wrong} == {"RETRY"}
    # #72의 사례: 기간과 지표 이름만 있는 질문을 청구 건수의 기본 기준(사고월)으로 해석했다.
    assert SEPTEMBER.expected == "PASS" and SEPTEMBER.query_ir.metrics == ["claim_count"]
    # 청구를 접수한 때를 직접 말한 질문을 사고월로 바꿔 넣은 해석은 잡아야 한다.
    assert RECEIVED.expected == "RETRY" and RECEIVED.query_ir == SEPTEMBER.query_ir
    # 같은 질문에 기준만 다른 해석이 쌍으로 있다. 하나는 통과하고 하나는 잡혀야 한다.
    paired = {c.question for c in right} & {c.question for c in wrong}
    assert len(paired) == 4
    for question in paired:
        pair = [c for c in TIME_BASIS_CASES if c.question == question]
        assert {c.query_ir.period.date_type for c in pair} == {"accident_month", "payment_month"}
    # 네 경우가 모두 있다: 밝히지 않음(기본 기준 / 다른 기준), 밝힘(같은 기준 / 다른 기준)
    for kind in ("밝히지 않음,", "기본 기준과 다름", "밝힌 기준과 같음", "밝힌 기준과 다름"):
        assert any(kind in c.name for c in TIME_BASIS_CASES)


def test_sentences_from_the_eval_set_are_marked() -> None:
    """평가 질문과 같은 문장은 따로 센다. 프롬프트를 고를 때 본 문장이기 때문이다."""
    marked = {c.question for c in TIME_BASIS_CASES if c.in_eval}
    assert marked == {
        "2018년 9월 보험금 청구는 몇 건이야?",  # a09, a15의 앞 질문
        "2019년 보험금 청구는 몇 건이야?",  # a06
        "2019년에 발생한 사고에 지급된 보험금 합계는 얼마야?",  # a05
        "A와 관련된 청구에서 2019년에 지급된 보험금 합계는 얼마야?",  # a01, a04의 문장이 들어 있음
    }
    held_out = [c for c in TIME_BASIS_CASES if not c.in_eval]
    assert sum(c.expected == "PASS" for c in held_out) == 7
    assert sum(c.expected != "PASS" for c in held_out) == 5
    assert not NOVEMBER.in_eval and NOVEMBER.query_ir.metrics == SEPTEMBER.query_ir.metrics


def test_case_sets() -> None:
    assert CASE_SETS["basic"] is CASES and CASE_SETS["time_basis"] is TIME_BASIS_CASES
    # 두 묶음에 같이 든 사례('지급 기준을 물었는데 사고월')는 한 번만 넣는다.
    assert len(ALL_CASES) == len(CASES) + len(TIME_BASIS_CASES) - 1
    assert len({c.name for c in ALL_CASES}) == len(ALL_CASES)


class FakeAnthropic:
    """정해 준 글을 응답으로 돌려주는 가짜 클라이언트."""

    def __init__(self) -> None:
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, *, text: str, stop_reason: str = "end_turn"):
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=7000, output_tokens=len(text)),
            stop_reason=stop_reason,
        )


def judge_through(client, verdict_for):
    """verdict_for가 정한 판정을, 클라이언트로 응답을 한 번 받은 것처럼 돌려주는 가짜 judge.

    판정이 None이면 잘린 응답을 받은 것으로 한다.
    """

    def judge(request: JudgeRequest) -> JudgeVerdict | None:
        verdict = verdict_for(request)
        if verdict is None:
            client.messages.create(text='{"verdict": "RET', stop_reason="max_tokens")
        else:
            client.messages.create(text=verdict.model_dump_json())
        return verdict

    return judge


def flaky(request: JudgeRequest) -> JudgeVerdict | None:
    """a09 문장의 맞는 해석을 막고, 접수한 때를 말한 틀린 해석은 판정하지 못한다."""
    case = case_of(request)
    if case is SEPTEMBER:
        return JudgeVerdict(
            verdict="RETRY", error_types=["TIME_BASIS_CONFUSION"], reason="기준이 다릅니다."
        )
    if case is RECEIVED:
        return None
    if case is NOVEMBER:  # 평가에 없는 맞는 해석도 막는다
        return JudgeVerdict(
            verdict="CLARIFY", reason="어느 쪽인가요?", clarify_options=["가", "나"]
        )
    return perfect_judge(request)


def test_tally_counts_held_out_and_eval_sentences_separately() -> None:
    recorder = RecordingClient(FakeAnthropic())

    outcomes = run(judge_through(recorder, flaky), TIME_BASIS_CASES, repeats=2, recorder=recorder)

    assert len(outcomes) == 34
    text = tally(outcomes)
    assert "  판정: RETRY (TIME_BASIS_CONFUSION) 2/2" in text
    assert (
        "[평가에 없는 문장] 통과해야 하는 사례 14번: 통과 12, 잘못 막음(오탐) 2, 판정 실패 0"
        in text
    )
    assert "[평가에 없는 문장] 잡아야 하는 사례 10번: 잡음 8, 놓침(미탐) 0, 판정 실패 2" in text
    assert "[평가 질문과 같은 문장] 통과해야 하는 사례 6번: 통과 4, 잘못 막음(오탐) 2" in text
    assert "[평가 질문과 같은 문장] 잡아야 하는 사례 4번: 잡음 4, 놓침(미탐) 0, 판정 실패 0" in text
    assert "[전체] 통과해야 하는 사례 20번: 통과 16, 잘못 막음(오탐) 4, 판정 실패 0" in text
    assert "판정을 얻지 못한 이유: 응답이 끝까지 오지 않음 2" in text
    # 판정을 얻지 못한 응답의 맨 앞 항목도 센다 (잘린 응답도 verdict로 시작했다)
    assert "응답에서 맨 앞에 나온 항목: verdict 34/34" in text
    assert "평균 입력 토큰 7,000, 평균 출력 토큰" in text
    assert text.endswith("판정 일치 28/34")


def test_passing_a_wrong_interpretation_is_a_miss() -> None:
    def judge(request: JudgeRequest) -> JudgeVerdict:
        if case_of(request) is RECEIVED:
            return JudgeVerdict(verdict="PASS", reason="질문과 같습니다.")
        return perfect_judge(request)

    text = tally(run(judge, TIME_BASIS_CASES, repeats=2))

    assert "[평가에 없는 문장] 잡아야 하는 사례 10번: 잡음 8, 놓침(미탐) 2, 판정 실패 0" in text
    assert "평균 시간" in text and "토큰" not in text  # 응답을 기록하지 않았으면 토큰 수는 없다


def test_calls_run_several_at_a_time_and_keep_their_own_responses() -> None:
    recorder = RecordingClient(FakeAnthropic())
    threads: set[int] = set()
    started = threading.Barrier(4, timeout=5)

    def verdict_for(request: JudgeRequest) -> JudgeVerdict:
        threads.add(threading.get_ident())
        if len(threads) <= 4:
            try:
                started.wait()  # 네 개가 동시에 들어와야 지나간다
            except threading.BrokenBarrierError:
                pass
        return perfect_judge(request)

    outcomes = run(
        judge_through(recorder, verdict_for),
        TIME_BASIS_CASES,
        repeats=2,
        workers=4,
        recorder=recorder,
    )

    assert len(threads) == 4
    # 순서는 넣은 순서와 같고, 응답은 그 호출의 것이다.
    assert [o.case for o in outcomes] == list(TIME_BASIS_CASES) * 2
    for o in outcomes:
        assert json.loads(o.raw)["verdict"] == o.verdict.verdict == o.case.expected
        assert o.first_field == "verdict" and o.stop_reason == "end_turn" and o.input_tokens == 7000


def test_tokens_of_a_format_retry_are_added_up() -> None:
    """형식이 어긋난 응답 뒤에 다시 부르면, 토큰은 두 호출의 합이고 원문은 마지막 응답이다."""
    bad = json.dumps({"verdict": "RETRY", "error_types": [], "reason": "다릅니다."})
    good = JudgeVerdict(verdict="PASS", reason="질문과 같습니다.").model_dump_json()
    replies = iter([bad, good, good])

    def create(**request):
        text = next(replies)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=7000, output_tokens=len(text)),
            stop_reason="end_turn",
        )

    recorder = RecordingClient(SimpleNamespace(messages=SimpleNamespace(create=create)))
    judge = claude_judge("test-model", mock_data_only=True, client=recorder)

    retried, once = run(judge, (CASES[0], CASES[0]), recorder=recorder)

    assert retried.verdict.verdict == "PASS" and retried.calls == 2
    assert retried.input_tokens == 14000
    assert retried.output_tokens == len(bad) + len(good)
    assert retried.raw == good and retried.stop_reason == "end_turn"
    # 다음 사례에는 앞 사례의 응답이 섞이지 않는다
    assert (once.calls, once.input_tokens, once.output_tokens) == (1, 7000, len(good))


def test_a_failed_call_is_recorded_and_the_run_goes_on() -> None:
    def judge(request: JudgeRequest) -> JudgeVerdict:
        if case_of(request) is SEPTEMBER:
            raise ConnectionError("연결 실패")
        return perfect_judge(request)

    outcomes = run(judge, TIME_BASIS_CASES)

    failed = [o for o in outcomes if o.error]
    assert len(outcomes) == 17 and [o.case for o in failed] == [SEPTEMBER]
    assert failed[0].error == "ConnectionError" and failed[0].failure == "호출 오류"
    assert "판정을 얻지 못한 이유: 호출 오류 1" in tally(outcomes)


def test_failure_kinds() -> None:
    def outcome(**fields) -> smoke.Outcome:
        return smoke.Outcome(SEPTEMBER, None, 1.0, **fields)

    assert (
        outcome(raw='{"verdict": "RET', stop_reason="max_tokens").failure
        == "응답이 끝까지 오지 않음"
    )
    assert outcome(raw='{"verdict": "RETRY"}', stop_reason="end_turn").failure == "형식이 맞지 않음"
    assert outcome().failure == "판정 실패"
    assert ask(perfect_judge, SEPTEMBER).failure is None


def scripted_main(monkeypatch, verdict_for, argv: list[str]) -> None:
    monkeypatch.setattr(smoke, "_anthropic_client", FakeAnthropic)
    monkeypatch.setattr(
        smoke,
        "claude_judge",
        lambda model, *, mock_data_only=False, client=None: judge_through(client, verdict_for),
    )
    monkeypatch.setattr("sys.argv", ["smoke", "--model", "test-model", *argv])
    smoke.main()


def test_main_with_repeats_prints_the_tally_and_writes_records(
    monkeypatch, capsys, tmp_path
) -> None:
    out = tmp_path / "results" / "judge.json"

    scripted_main(
        monkeypatch,
        perfect_judge,
        ["--cases", "time_basis", "--repeats", "2", "--workers", "3", "--out", str(out)],
    )

    printed = capsys.readouterr().out
    assert "[전체] 통과해야 하는 사례 20번: 통과 20, 잘못 막음(오탐) 0, 판정 실패 0" in printed
    assert "[전체] 잡아야 하는 사례 14번: 잡음 14, 놓침(미탐) 0, 판정 실패 0" in printed
    assert "응답에서 맨 앞에 나온 항목: verdict 34/34" in printed
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["model"] == "test-model" and len(saved["outcomes"]) == 34
    first = saved["outcomes"][0]
    assert first["question"] == "2018년 9월 보험금 청구는 몇 건이야?" and first["in_eval"] is True
    assert first["verdict"] == "PASS" and first["failure"] is None and first["error"] is None
    assert first["first_field"] == "verdict" and first["stop_reason"] == "end_turn"
    assert first["input_tokens"] == 7000 and json.loads(first["raw"])["verdict"] == "PASS"


@pytest.mark.parametrize(("expected_first", "stops"), [("verdict", False), ("findings", True)])
def test_main_checks_the_first_field_before_the_run(
    monkeypatch, capsys, expected_first, stops
) -> None:
    calls: list[JudgeRequest] = []

    def counting(request: JudgeRequest) -> JudgeVerdict:
        calls.append(request)
        return perfect_judge(request)

    argv = ["--cases", "time_basis", "--repeats", "2", "--expect-first", expected_first]
    if stops:
        with pytest.raises(SystemExit) as stopped:
            scripted_main(monkeypatch, counting, argv)
        assert stopped.value.code == 3
        assert len(calls) == 1  # 먼저 한 번만 부르고 멈춘다
        assert "멈춤: 응답의 맨 앞 항목이 verdict입니다 (findings 기대)." in capsys.readouterr().out
    else:
        scripted_main(monkeypatch, counting, argv)
        assert len(calls) == 1 + 34
        assert "응답 원문 (먼저 한 번): {" in capsys.readouterr().out


@pytest.mark.parametrize("option", ["--repeats", "--workers"])
def test_main_rejects_zero(monkeypatch, option) -> None:
    monkeypatch.setattr("sys.argv", ["smoke", "--model", "test-model", option, "0"])
    with pytest.raises(SystemExit) as stopped:
        smoke.main()
    assert stopped.value.code == 2
