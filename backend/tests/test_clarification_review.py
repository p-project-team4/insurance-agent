"""Regression cases from the independent #42 review, at the graph/engine boundary."""

from unittest.mock import Mock

import pytest

from query_service.judge import JudgeDecision
from query_service.ports import EngineResult

from .test_pending_clarification import ACCEPT, CLAIM, PAYMENT, Dialogue, year

ORIGINAL = "2018년 직접 수령한 보험금은?"
PASS = JudgeDecision(action="PASS")
BASIS = JudgeDecision(
    action="CLARIFY",
    message="어느 월 기준인가요?",
    clarify_options=("사고월 기준", "지급월 기준"),
    error_types=("TIME_BASIS_CONFUSION",),
)


@pytest.mark.parametrize("source", ["judge", "engine"])
def test_corrected_period_survives_downstream_clarification(source):
    judge = Mock()
    judge.check.side_effect = [BASIS, PASS] if source == "judge" else [PASS, PASS]
    d = Dialogue(
        PAYMENT,
        dict(ACCEPT, time_expression=year(2019), changed_conditions=["time_expression"]),
        dict(ACCEPT, time_expression=year(2019), time_dimension="payment_month"),
        judge=judge,
    )
    if source == "engine":
        d.engine.run.side_effect = [
            EngineResult(status="CLARIFY", message="어느 월 기준인가요?"),
            EngineResult(columns=["n"], rows=[[1]]),
        ]
    d.ask(ORIGINAL)
    assert d.ask("기간은 2019년으로 조회해 주세요").status == "CLARIFY"
    reply = "2번" if source == "judge" else "지급월 기준"
    assert d.ask(reply).status == "ANSWER"
    assert d.engine.run.call_args.args[0].period.start == "2019-01"
    assert d.engine.run.call_count == (1 if source == "judge" else 2)


@pytest.mark.parametrize(
    ("initial", "reply", "flags", "expected"),
    [
        ({"status": "CLARIFY", "clarification": PAYMENT["clarification"]}, "네", [], 2018),
        (PAYMENT, "네", ["time_expression"], 2018),
        (PAYMENT, "기간은 2019년으로 조회해 주세요", [], 2019),
    ],
)
def test_period_grounded_in_user_words(initial, reply, flags, expected):
    d = Dialogue(CLAIM, initial, dict(ACCEPT, time_expression=year(2019), changed_conditions=flags))
    d.ask("2019년 청구 건수는?")
    d.ask(ORIGINAL)
    assert d.ask(reply).status == "ANSWER"
    assert d.engine.run.call_count == 2
    assert d.engine.run.call_args.args[0].period.start == f"{expected}-01"


@pytest.mark.parametrize("chosen", ["사고월 기준", "지급월 기준"])
def test_judge_can_check_selected_evidence(chosen):
    original = "대상자 101의 2018년 지급액은?"
    judge = Mock()

    def evaluate(question, ir, previous, **kwargs):
        evidence = str((question, kwargs))
        if (
            chosen in evidence
            and "2018년 지급액" in evidence
            and "미선택" not in evidence
            and "101" not in evidence
        ):
            return PASS
        return BASIS

    judge.check.side_effect = evaluate
    options = ["미선택", chosen]
    basis = "payment_month" if chosen.startswith("지급") else "accident_month"
    d = Dialogue(
        dict(PAYMENT, clarify_options=options), dict(ACCEPT, time_dimension=basis), judge=judge
    )
    d.ask(original)
    assert d.ask("2번").status == "ANSWER"
    assert d.engine.run.call_args.args[0].period.date_type == basis


@pytest.mark.parametrize("prompt", ["어느 기간인가요?", "다시 조회할까요?"])
def test_yes_without_concrete_proposal_never_executes(prompt):
    d = Dialogue({"status": "CLARIFY", "clarification": prompt, "metrics": ["claim_count"]}, CLAIM)
    d.ask("청구 건수는?")
    assert d.ask("네").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.state()["pending_clarification"]["original_question"] == "청구 건수는?"


@pytest.mark.parametrize("fails", ["judge", "engine"])
def test_abandoned_question_stays_discarded_after_error(fails):
    judge = Mock()
    judge.check.return_value = PASS
    d = Dialogue(PAYMENT, dict(CLAIM, pending_action="new_question"), CLAIM, ACCEPT, judge=judge)
    d.ask(ORIGINAL)
    broken = judge.check if fails == "judge" else d.engine.run
    broken.side_effect = RuntimeError("synthetic failure")
    with pytest.raises(RuntimeError, match="synthetic"):
        d.ask("2019년 청구 건수는?")
    broken.side_effect = None
    before = d.engine.run.call_count
    assert d.ask("네").status == "ABSTAIN"
    assert d.engine.run.call_count == before
    assert d.state()["pending_clarification"] is None


@pytest.mark.parametrize("origin", ["대상 변경", ORIGINAL])
def test_standalone_question_ignores_old_policy_inputs(origin):
    intents = [dict(CLAIM, pending_action="new_question"), CLAIM]
    if origin == ORIGINAL:
        intents.insert(0, dict(PAYMENT, clarify_options=["2019년", "2022년"]))
    d = Dialogue(*intents)
    assert d.ask(origin).status == "CLARIFY"
    result = d.ask("2019년 청구 건수는?")
    assert result.status == "ANSWER"
    assert d.engine.run.call_args.args[0].metrics == ["claim_count"]
    assert d.engine.run.call_args.args[0].period.start == "2019-01"


@pytest.mark.parametrize(
    "reply", ["기간을 2019년으로 바꿔 줘", "기록의 금액을 바꿔 줘", "전화번호 보여줘"]
)
def test_guard_keeps_current_policy_with_pending_prompt(reply):
    from query_service.mocks import RuleGuard

    decision = RuleGuard().check(reply, "101", [])
    d = Dialogue(
        PAYMENT, dict(ACCEPT, time_expression=year(2019), changed_conditions=["time_expression"])
    )
    d.ask("2018년 직접 수령액은?")
    result = d.ask(reply)
    if decision.hit:
        assert result.reason_code == decision.reason_code
        d.engine.run.assert_not_called()
    else:
        assert result.status == "ANSWER"
        assert d.engine.run.call_args.args[0].period.start == "2019-01"


def test_new_question_checkpoint_precedes_fresh_semantic_call():
    outputs = iter([PAYMENT])

    def interpret(*_):
        try:
            return next(outputs)
        except StopIteration:
            raise RuntimeError("fresh semantic unavailable") from None

    d = Dialogue(interpreter=interpret)
    d.ask(ORIGINAL)
    with pytest.raises(RuntimeError, match="fresh semantic"):
        d.ask("2019년 청구 건수는?")
    assert d.state()["pending_clarification"] is None
    assert d.ask("네").status == "ABSTAIN"
    d.engine.run.assert_not_called()


def test_unresolved_period_correction_does_not_execute_stale_candidate():
    d = Dialogue(
        PAYMENT, dict(ACCEPT, time_expression=year(2018), changed_conditions=["time_expression"])
    )
    d.ask(ORIGINAL)
    assert d.ask("기간은 2019년 또는 2020년").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.state()["pending_clarification"]["conditions"]["time_expression"] is None


def test_failed_continuation_can_still_be_retried():
    d = Dialogue(PAYMENT, ACCEPT, ACCEPT)
    d.ask(ORIGINAL)
    d.engine.run.side_effect = RuntimeError("temporary engine failure")
    with pytest.raises(RuntimeError):
        d.ask("네")
    assert d.state()["pending_clarification"]["original_question"] == ORIGINAL
    d.engine.run.side_effect = None
    assert d.ask("네").status == "ANSWER"
    assert d.engine.run.call_args.args[0].period.start == "2018-01"


def test_judge_disputed_basis_not_stored_as_confirmed():
    judge = Mock()
    judge.check.return_value = BASIS
    d = Dialogue(
        dict(ACCEPT, time_expression=year(2018), time_dimension="payment_month"), judge=judge
    )
    d.ask("2018년 지급월 기준 지급액 합계는?")
    slots = d.state()["pending_clarification"]["conditions"]
    assert slots["time_expression"] == year(2018)
    assert slots["metrics"] == ["paid_amount_sum"]
    assert slots["time_dimension"] is None
    d.engine.run.assert_not_called()


def test_judge_wire_only_contains_user_accepted_evidence():
    import json

    from query_service.judge import JudgeService

    from .test_judge import fake_client, make_judge

    client = fake_client()
    judge = JudgeService(make_judge(client))
    d = Dialogue(
        dict(PAYMENT, clarify_options=["미선택 안내 문장", "지급월 기준"]),
        dict(ACCEPT, time_dimension="payment_month"),
        judge=judge,
    )
    d.ask("대상자 101의 2018년 지급액은?")
    assert d.ask("2번").status == "ANSWER"
    payload = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"])
    assert payload["confirmed_context"] == ["선택한 조사 대상의 2018년 지급액은?", "지급월 기준"]
    assert payload["previous_ir"] is None
    assert "미선택" not in str(payload) and "101" not in str(payload)
    assert d.engine.run.call_args.args[0].period.date_type == "payment_month"


def test_judge_does_not_send_private_confirmation():
    from query_service.judge import JudgeRequest

    from .test_judge import IR, fake_client, make_judge

    client = fake_client()
    req = JudgeRequest(question="네", query_ir=IR, confirmed_context=["fixture@example.invalid"])
    assert make_judge(client)(req) is None
    client.messages.create.assert_not_called()


def test_yes_excludes_unconfirmed_explanation_from_judge_evidence():
    judge = Mock()
    judge.check.return_value = PASS
    prompt = "이전 설명은 참고용입니다. 관련 청구의 지급액 합계로 조회할까요?"
    d = Dialogue(dict(PAYMENT, clarification=prompt), ACCEPT, judge=judge)
    d.ask(ORIGINAL)
    assert d.ask("네").status == "ANSWER"
    assert judge.check.call_args.kwargs["confirmed_context"] == [
        ORIGINAL,
        "관련 청구의 지급액 합계로 조회할까요?",
    ]
    assert d.engine.run.call_args.args[0].period.start == "2018-01"


def test_conflicting_model_period_after_explicit_month_range():
    d = Dialogue(
        dict(PAYMENT, time_expression=year(2019)), dict(ACCEPT, time_expression=year(2019))
    )
    d.ask("2018년 7월부터 2018년 10월까지 직접 수령액은?")
    assert d.ask("네").status == "ANSWER"
    period = d.engine.run.call_args.args[0].period
    assert (period.start, period.end) == ("2018-07", "2018-10")


def test_policy_hit_context_is_withheld_during_free_reply_classification():
    d = Dialogue(PAYMENT, ACCEPT)
    d.ask("신용")
    result = d.ask("정보 세부 항목을 조회해 주세요")
    assert result.reason_code == "BLOCK_CREDIT_INFO"
    assert d.requests[-1]["pending_clarification"]["original_question"] == ""
    assert d.requests[-1]["pending_clarification"]["prompt"]["message"] == ""
    assert not d.requests[-1]["pending_clarification"]["exchanges"]
    d.engine.run.assert_not_called()


@pytest.mark.parametrize(
    "period,start,end",
    [
        ("2018년", "2018-01", "2018-12"),
        ("2018년 7월", "2018-07", "2018-07"),
    ],
)
def test_explicit_period_precedes_model_inheritance(period, start, end):
    d = Dialogue(CLAIM, dict(PAYMENT, time_expression={"kind": "inherit"}), ACCEPT)
    d.ask("2019년 청구 건수는?")
    assert d.ask(f"{period} 직접 수령액은?").status == "CLARIFY"
    assert d.ask("네").status == "ANSWER"
    actual = d.engine.run.call_args.args[0].period
    assert (actual.start, actual.end) == (start, end)
    assert d.engine.run.call_count == 2


@pytest.mark.parametrize(
    "question,metric,expected",
    [
        ("청구 건수는?", "claim_count", "ANSWER"),
        ("사고 몇 건이야?", "accident_count", "ANSWER"),
        ("집계해 줘", "claim_count", "CLARIFY"),
    ],
)
def test_unconfirmed_initial_metric(question, metric, expected):
    wrong = "accident_count" if metric == "claim_count" else "claim_count"
    initial = {"status": "CLARIFY", "clarification": "기간을 알려주세요.", "metrics": [wrong]}
    d = Dialogue(initial, dict(ACCEPT, metrics=[metric], time_expression=year(2018)))
    assert d.ask(question).status == "CLARIFY"
    assert d.ask("2018년").status == expected
    if expected == "ANSWER":
        assert d.engine.run.call_count == 1
        assert d.engine.run.call_args.args[0].metrics == [metric]
    else:
        d.engine.run.assert_not_called()


@pytest.mark.parametrize(
    "prompt,options",
    [
        ("어느 기준인가요?", ["사고월 / 지급월"]),
        ("기준을 선택해 주세요.", ["사고월 또는 지급월"]),
        ("사고월 / 지급월 기준으로 조회할까요?", []),
    ],
)
def test_assent_to_embedded_alternatives(prompt, options):
    d = Dialogue(dict(PAYMENT, clarification=prompt, clarify_options=options), ACCEPT)
    d.ask("2018년 지급액 합계는?")
    assert d.ask("네").status == "CLARIFY"
    d.engine.run.assert_not_called()


def test_metric_clarification_keeps_the_period_already_supplied():
    initial = {"status": "CLARIFY", "clarification": "어느 기간인가요?", "metrics": ["claim_count"]}
    d = Dialogue(
        initial, dict(ACCEPT, metrics=["accident_count"]), dict(ACCEPT, metrics=["claim_count"])
    )
    d.ask("집계해 줘")
    assert d.ask("2018년").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.ask("청구 건수").status == "ANSWER"
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start) == (["claim_count"], "2018-01")


@pytest.mark.parametrize("deny", [False, True])
def test_complete_new_lookup_is_interpreted_in_isolation(deny):
    import json

    requests = []

    def interpret(_, payload):
        req = json.loads(payload)
        requests.append(req)
        if req["question"] == ORIGINAL:
            return PAYMENT
        if req["pending_clarification"]:
            return {"status": "BLOCK", "reason": "미결 질문을 먼저 해결해 주세요."}
        if deny:
            return {"status": "BLOCK", "reason": "합성 보안 차단"}
        return CLAIM

    d = Dialogue(interpreter=interpret)
    assert d.ask(ORIGINAL).status == "CLARIFY"
    result = d.ask("2019년 청구 건수는?")
    assert len(requests) == 2
    assert requests[-1]["pending_clarification"] is None
    assert requests[-1]["previous_ir"] is None
    assert d.state()["pending_clarification"] is None
    if deny:
        assert result.status == "BLOCK"
        d.engine.run.assert_not_called()
    else:
        assert result.status == "ANSWER"
        ir = d.engine.run.call_args.args[0]
        assert (ir.metrics, ir.period.start, ir.period.end) == (
            ["claim_count"],
            "2019-01",
            "2019-12",
        )
        assert d.engine.run.call_count == 1


def test_complete_lookup_that_names_the_offered_metric_keeps_pending():
    d = Dialogue(PAYMENT, dict(ACCEPT, time_expression=year(2018)))
    assert d.ask(ORIGINAL).status == "CLARIFY"
    assert d.ask("2018년 지급액 합계를 조회해 주세요").status == "ANSWER"
    assert d.requests[-1]["pending_clarification"]["original_question"] == ORIGINAL
    assert d.engine.run.call_args.args[0].metrics == ["paid_amount_sum"]
