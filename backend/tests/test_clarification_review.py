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
    original = "2018년 관련 청구에 기록된 지급액 합계는?"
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
    d.ask(original)
    assert d.ask("기간은 2019년으로 조회해 주세요").status == "CLARIFY"
    reply = "2번" if source == "judge" else "지급월 기준"
    assert d.ask(reply).status == "ANSWER"
    assert d.engine.run.call_args.args[0].period.start == "2019-01"
    assert d.engine.run.call_count == (1 if source == "judge" else 2)
    correction = "기간은 2019년으로 조회해 주세요"
    first, second = judge.check.call_args_list
    assert first.kwargs["confirmed_context"] == [original, correction]
    assert second.kwargs["confirmed_context"] == [original, correction, "지급월 기준"]
    for call in (first, second):
        assert (call.args[1].period.start, call.args[1].period.end) == ("2019-01", "2019-12")


def test_corrected_period_and_scope_consent_survive_downstream_judge_clarification():
    """Personal receipt wording waits for explicit consent and keeps the corrected 2019 period."""
    judge = Mock()
    judge.check.side_effect = [BASIS, PASS]
    d = Dialogue(
        PAYMENT,
        dict(ACCEPT, time_expression=year(2019), changed_conditions=["time_expression"]),
        ACCEPT,
        dict(ACCEPT, time_expression=year(2019), time_dimension="payment_month"),
        judge=judge,
    )
    d.ask(ORIGINAL)
    # Period correction alone cannot bypass scope consent (Engine 0 calls, Judge 0 calls).
    assert d.ask("기간은 2019년으로 조회해 주세요").status == "CLARIFY"
    assert d.engine.run.call_count == 0 and judge.check.call_count == 0
    assert d.state()["pending_clarification"]["conditions"]["time_expression"] == year(2019)
    # Explicit scope consent triggers Judge BASIS CLARIFY while keeping 2019 period.
    assert d.ask("네").status == "CLARIFY"
    assert d.engine.run.call_count == 0 and judge.check.call_count == 1
    assert d.state()["pending_clarification"]["conditions"]["time_expression"] == year(2019)
    assert d.state()["pending_clarification"]["conditions"]["needs_payment_scope_consent"] is False
    # Answering Judge's basis option executes with corrected 2019 period.
    assert d.ask("2번").status == "ANSWER"
    assert d.engine.run.call_count == 1
    assert d.engine.run.call_args.args[0].period.start == "2019-01"
    assert d.engine.run.call_args.args[0].period.date_type == "payment_month"


@pytest.mark.parametrize(
    ("initial", "reply", "flags", "expected", "needs_consent"),
    [
        ({"status": "CLARIFY", "clarification": PAYMENT["clarification"]}, "네", [], 2018, False),
        (PAYMENT, "네", ["time_expression"], 2018, False),
        (PAYMENT, "기간은 2019년으로 조회해 주세요", [], 2019, True),
    ],
)
def test_period_grounded_in_user_words(initial, reply, flags, expected, needs_consent):
    outputs = [CLAIM, initial, dict(ACCEPT, time_expression=year(2019), changed_conditions=flags)]
    if needs_consent:
        outputs.append(ACCEPT)
    d = Dialogue(*outputs)
    d.ask("2019년 청구 건수는?")
    d.ask(ORIGINAL)
    if needs_consent:
        assert d.ask(reply).status == "CLARIFY"
        assert d.engine.run.call_count == 1
        assert d.state()["pending_clarification"]["conditions"]["time_expression"] == year(expected)
        assert d.ask("네").status == "ANSWER"
    else:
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
    d.ask("2018년 지급액 합계는?")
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


@pytest.mark.parametrize(
    "reply,candidate",
    [
        ("2018년이 아니라 전체 기간으로 조회해 주세요", dict(PAYMENT, pending_action="continue")),
        ("2019년은 빼고 조회해 줘", dict(ACCEPT, time_expression=year(2018))),
        (
            "2019년 3월 한 달 전",
            dict(ACCEPT, time_expression={"kind": "month", "month": "2019-02"}),
        ),
        (
            "2019년 3월의 다음 달",
            dict(ACCEPT, time_expression={"kind": "month", "month": "2019-04"}),
        ),
    ],
)
def test_qualified_date_never_pins_an_excluded_or_anchor_date(reply, candidate):
    d = Dialogue(PAYMENT, candidate, ACCEPT)
    d.ask("2018년부터 2019년까지 지급액 합계는?")
    assert d.ask(reply).status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.state()["pending_clarification"]["conditions"]["time_expression"] is None
    assert d.ask("2019년 2월").status == "ANSWER"
    period = d.engine.run.call_args.args[0].period
    assert (period.start, period.end) == ("2019-02", "2019-02")


@pytest.mark.parametrize("downstream", [False, True])
def test_recent_months_survive_basis_confirmation(downstream):
    recent = {"kind": "recent_months", "value": 6}
    initial = dict(CLAIM, time_expression=recent)
    judge = Mock()
    if downstream:
        judge.check.side_effect = [BASIS, PASS]
    else:
        initial.update(
            status="CLARIFY",
            clarification=BASIS.message,
            clarify_options=list(BASIS.clarify_options),
        )
        judge.check.return_value = PASS
    d = Dialogue(
        initial, dict(ACCEPT, metrics=["claim_count"], time_dimension="accident_month"), judge=judge
    )
    assert d.ask("최근 6개월 청구 건수는?").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.ask("사고월 기준").status == "ANSWER"
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start, ir.period.end, ir.period.date_type) == (
        ["claim_count"],
        "2020-01",
        "2020-06",
        "accident_month",
    )


@pytest.mark.parametrize("end,expected", [("2018-09", "ANSWER"), ("2018-05", "ABSTAIN")])
def test_normalized_range_overlap(end, expected):
    d = Dialogue(
        dict(PAYMENT, clarification="기간은?", metrics=["claim_count"]),
        dict(ACCEPT, metrics=["claim_count"]),
    )
    d.ask("청구 건수는?")
    assert d.ask(f"2018-03 ~ {end}").status == expected
    if expected == "ANSWER":
        ir = d.engine.run.call_args.args[0]
        assert (ir.period.start, ir.period.end, ir.metrics) == ("2018-03", end, ["claim_count"])
    else:
        d.engine.run.assert_not_called()


def test_detector_from_pending_history_does_not_stop_new_question():
    from query_service.ports import Decision

    detector = Mock()
    detector.check.side_effect = lambda q, t, history: (
        Decision(True, message="이전 질문 확인") if history else Decision.passed()
    )
    d = Dialogue(PAYMENT, CLAIM, detector=detector)
    d.ask(ORIGINAL)
    assert d.ask("2019년 청구 건수는?").status == "ANSWER"
    assert d.engine.run.call_args.args[0].metrics == ["claim_count"]


def test_metric_change_survives_unclear_period():
    d = Dialogue(
        dict(PAYMENT, metrics=["claim_count"]),
        dict(ACCEPT, metrics=["accident_count"], changed_conditions=["metrics"]),
        dict(ACCEPT, metrics=["accident_count"]),
    )
    d.ask("2019년 청구 건수는?")
    assert d.ask("사고 건수로 조회하고 기간은 최근 몇 년으로 할게요").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.ask("2018년").status == "ANSWER"
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start) == (["accident_count"], "2018-01")


@pytest.mark.parametrize("unconfirmed", ["accident_count", "claim_count"])
def test_judge_metric_confusion_requires_new_evidence(unconfirmed):
    judge = Mock()
    judge.check.side_effect = [
        JudgeDecision(
            action="CLARIFY", message="어느 지표인가요?", error_types=("METRIC_CONFUSION",)
        ),
        PASS,
    ]
    d = Dialogue(
        dict(CLAIM, time_expression=year(2018)),
        dict(ACCEPT, metrics=[unconfirmed]),
        dict(ACCEPT, metrics=["accident_count"]),
        judge=judge,
    )
    assert d.ask("2018년 청구 건수는?").status == "CLARIFY"
    assert d.ask("2019년").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.ask("사고 건수").status == "ANSWER"
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start) == (["accident_count"], "2019-01")


def test_topic_particle_count_survives_basis_clarification():
    d = Dialogue(
        dict(PAYMENT, metrics=["claim_count"]),
        dict(ACCEPT, metrics=[], time_dimension="accident_month"),
    )
    d.ask("2019년 청구는 몇 건이야?")
    assert d.ask("사고월 기준").status == "ANSWER"
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start) == (["claim_count"], "2019-01")


@pytest.mark.parametrize(
    "reply,status",
    [
        ("2019년 청구 건수는?", "ANSWER"),
        ("1번", "BLOCK"),
        ("대상자 102의 청구 건수는?", "BLOCK"),
    ],
)
def test_mismatched_old_target_only_blocks_continuation(reply, status):
    d = Dialogue(CLAIM)
    assert d.ask("102번 대상자가 가해자인가요?").status == "CLARIFY"
    assert d.ask(reply).status == status
    if status == "ANSWER":
        ir, scope = d.engine.run.call_args.args
        assert (ir.subject, ir.metrics, scope.allowed_join_sns) == ("101", ["claim_count"], {101})
        assert d.requests[-1]["pending_clarification"] is None
    else:
        assert not d.requests
        d.engine.run.assert_not_called()


@pytest.mark.parametrize("action,status", [("continue", "BLOCK"), ("new_question", "ANSWER")])
def test_free_reply_with_stale_target_classifies_without_old_text(action, status):
    d = Dialogue(dict(CLAIM, pending_action=action), CLAIM)
    d.ask("102번 대상자가 가해자인가요?")
    assert d.ask("지난 질의와 별도로 청구 내역을 집계해 줘").status == status
    assert "102" not in str(d.requests)
    if status == "ANSWER":
        assert d.engine.run.call_args.args[0].subject == "101"
        assert d.requests[-1]["pending_clarification"] is None
    else:
        d.engine.run.assert_not_called()


def test_prefixed_calendar_year_does_not_become_relative_duration():
    d = Dialogue(
        dict(PAYMENT, clarification="어느 기간인가요?", metrics=["claim_count"]),
        dict(ACCEPT, metrics=["claim_count"], time_expression=year(2019)),
    )
    assert d.ask("청구 건수는?").status == "CLARIFY"
    assert d.ask("지난 2019년에").status == "ANSWER"
    period = d.engine.run.call_args.args[0].period
    assert (period.start, period.end) == ("2019-01", "2019-12")


def test_unhandled_relative_year_does_not_override_interpretation():
    d = Dialogue(
        dict(PAYMENT, clarification="어느 기간인가요?", metrics=["claim_count"]),
        dict(ACCEPT, metrics=["claim_count"], time_expression=year(2019)),
    )
    d.ask("청구 건수는?")
    assert d.ask("재작년에").status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.state()["pending_clarification"]["conditions"]["time_expression"] is None


@pytest.mark.parametrize("alternative", ["또는", "아니면"])
def test_metric_alternative_preserves_calendar_year(alternative):
    d = Dialogue(
        dict(
            PAYMENT,
            clarification="어떤 지표인가요?",
            clarify_options=["청구 건수", "사고 건수"],
            time_expression=year(2019),
        ),
        dict(ACCEPT, metrics=["claim_count"]),
    )
    d.ask(f"2019년 청구 건수 {alternative} 사고 건수")
    assert d.ask("청구 건수").status == "ANSWER"
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start, ir.period.end) == (["claim_count"], "2019-01", "2019-12")


def test_issue75_inherited_role_survives_judge_basis_invalidation_in_graph():
    """#75 + invalidation: inherited role survives Judge TIME_BASIS_CONFUSION."""
    judge = Mock()
    judge.check.side_effect = [PASS, BASIS, PASS]
    d = Dialogue(
        dict(CLAIM, role="insured"),
        {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "role": "insured",
            "inherit": ["role"],
            "time_expression": year(2019),
            "time_dimension": "payment_month",
        },
        dict(ACCEPT, time_dimension="payment_month"),
        judge=judge,
    )
    assert d.ask("2019년 피보험자 청구 건수는?").status == "ANSWER"
    stop = d.ask("2019년 피보험자 지급액 합계는?")
    assert stop.status == "CLARIFY"
    assert d.engine.run.call_count == 1
    cond = d.state()["pending_clarification"]["conditions"]
    assert cond["role"] == "insured"
    assert cond["origins"]["role"] == "inherited"
    assert cond["time_dimension"] is None
    assert "time_dimension" in cond["disputed_fields"]

    final = d.ask("2번")
    assert final.status == "ANSWER"
    assert d.engine.run.call_count == 2
    ir = d.engine.run.call_args.args[0]
    assert (ir.role, ir.metrics, ir.period.date_type) == (
        "insured",
        ["paid_amount_sum"],
        "payment_month",
    )


def test_b6_period_hallucination_never_reaches_engine_in_graph():
    """B6 end-to-end: hallucinated data_reference_month stops at CLARIFY with 0 Engine calls."""
    d = Dialogue(
        {
            "status": "RESOLVED",
            "metrics": ["investigated_claim_count"],
            "time_expression": {"kind": "month", "month": "2020-06"},
            "time_dimension": "payment_month",
        },
        {
            "status": "RESOLVED",
            "pending_action": "continue",
            "time_expression": year(2019),
        },
    )
    first = d.ask("지급조사된 청구가 몇 건이야?")
    assert first.status == "CLARIFY"
    assert first.evidence.query_ir is None
    d.engine.run.assert_not_called()
    cond = d.state()["pending_clarification"]["conditions"]
    assert cond["metrics"] == ["investigated_claim_count"]
    assert cond["time_expression"] is None
    assert cond["time_dimension"] is None

    second = d.ask("2019년")
    assert second.status == "ANSWER"
    assert d.engine.run.call_count == 1
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start, ir.period.end) == (
        ["investigated_claim_count"],
        "2019-01",
        "2019-12",
    )


def test_c5_t3_pending_metric_convergence_executes_once_on_turn3_in_graph():
    """C5.T3 end-to-end: stuck repeated CLARIFY converges on explicit metric reply."""
    options = ["기록된 보험금 지급액 합계", "보험 사고 건수"]
    d = Dialogue(
        {
            "status": "CLARIFY",
            "clarification": "어느 항목을 조회할까요?",
            "clarify_options": options,
        },
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "time_expression": year(2019),
            "clarification": "어느 항목을 조회할까요?",
            "clarify_options": options,
        },
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "metrics": [],
            "time_expression": year(2019),
            "clarification": "어느 항목을 조회할까요?",
            "clarify_options": options,
        },
    )
    assert d.ask("지급액 또는 사고 건수 알려줘.").status == "CLARIFY"
    assert d.ask("2019년.").status == "CLARIFY"
    d.engine.run.assert_not_called()
    ans = d.ask("사고 건수.")
    assert ans.status == "ANSWER"
    assert d.engine.run.call_count == 1
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start, ir.period.end, ir.period.date_type) == (
        ["accident_count"],
        "2019-01",
        "2019-12",
        "accident_month",
    )


def test_c1_t3_explicit_scope_consent_converges_after_basis_reply_in_graph():
    """C1.T1->T2->T3: 0 Engine calls before consent, 1 exact call on consent."""
    scope_msg = (
        "대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요? "
        "이 범위에 동의하시면 진행하겠습니다."
    )
    d = Dialogue(
        {
            "status": "CLARIFY",
            "metrics": ["paid_amount_sum"],
            "time_expression": year(2018),
            "time_dimension": "payment_month",
            "requires_input": True,
            "clarify_options": ["대상자 관련 청구 전체에 기록된 지급액 합계로 조회하겠습니다."],
            "clarification": scope_msg,
            "applied_rules": ["payment_attribution_scope"],
        },
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "requires_input": True,
            "clarify_options": ["대상자 관련 청구 전체에 기록된 지급액 합계로 조회하겠습니다."],
            "clarification": scope_msg,
            "applied_rules": ["payment_attribution_scope"],
        },
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "requires_input": True,
            "clarify_options": ["지급월 기준으로 2018년에 기록된 지급액 합계를 조회하시겠습니까?"],
            "clarification": "현재 입력은 범위 동의 의사로 보입니다. 함께 진행할까요?",
            "applied_rules": ["payment_attribution_scope"],
        },
    )
    assert d.ask("2018년에 직접 수령한 보험금은?").status == "CLARIFY"
    assert d.ask("지급월 기준").status == "CLARIFY"
    d.engine.run.assert_not_called()
    cond2 = d.state()["pending_clarification"]["conditions"]
    assert cond2["needs_payment_scope_consent"] is True
    assert cond2["time_dimension"] == "payment_month"

    ans = d.ask("대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요")
    assert ans.status == "ANSWER"
    assert d.engine.run.call_count == 1
    ir = d.engine.run.call_args.args[0]
    assert (ir.metrics, ir.period.start, ir.period.end, ir.period.date_type) == (
        ["paid_amount_sum"],
        "2018-01",
        "2018-12",
        "payment_month",
    )


def test_period_contradiction_retries_and_never_executes_wrong_period_in_graph():
    """Explicit period contradiction triggers RETRY with feedback and executes only corrected IR."""
    d = Dialogue(
        {
            "status": "RESOLVED",
            "metrics": ["accident_count"],
            "time_expression": year(2019),
        },
        {
            "status": "RESOLVED",
            "metrics": ["accident_count"],
            "time_expression": {"kind": "range", "start": "2019-01", "end": "2019-06"},
        },
    )
    ans = d.ask("2019년 상반기 사고 건수 알려줘.")
    assert ans.status == "ANSWER"
    assert d.engine.run.call_count == 1
    assert len(d.requests) == 2
    assert d.requests[1]["feedback"]
    ir = d.engine.run.call_args.args[0]
    assert (ir.period.start, ir.period.end) == ("2019-01", "2019-06")


def test_previous_origins_preserves_explicit_basis_and_never_promotes_default_in_graph():
    """Session state keeps explicit SlotOrigin across ANSWER turns and resets on target switch."""
    # 1. Explicit time_dimension in Turn 1 survives Turn 2 follow-up as inherited.
    d_explicit = Dialogue(
        {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "time_expression": year(2019),
            "time_dimension": "payment_month",
        },
        {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "time_expression": year(2018),
            "time_dimension": "payment_month",
            "inherit": ["metrics", "dimensions", "group_by", "role"],
            "changed_conditions": ["time_expression"],
        },
        {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "time_expression": year(2019),
            "time_dimension": "payment_month",
        },
    )
    assert d_explicit.ask("2019년 지급월 기준으로 지급액 합계는?").status == "ANSWER"
    assert d_explicit.state()["previous_origins"]["time_dimension"] == "explicit"
    assert d_explicit.ask("기간은 2018년으로 조회해 주세요").status == "ANSWER"
    assert d_explicit.state()["previous_origins"]["time_dimension"] == "inherited"
    # Switching target resets previous_origins alongside previous_ir.
    assert d_explicit.ask("2019년 지급액 합계는?", target="102").status == "ANSWER"
    assert "time_dimension" not in (d_explicit.state().get("previous_origins") or {})

    # 2. Default time_dimension in Turn 1 is NEVER promoted on Turn 2.
    d_default = Dialogue(
        {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "time_expression": year(2019),
            "time_dimension": "payment_month",
        },
        {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "time_expression": year(2018),
            "time_dimension": "payment_month",
            "inherit": ["metrics", "dimensions", "group_by", "role"],
            "changed_conditions": ["time_expression"],
        },
    )
    assert d_default.ask("2019년 지급액 합계는?").status == "ANSWER"
    assert "time_dimension" not in d_default.state()["previous_origins"]
    assert d_default.ask("기간은 2018년으로 조회해 주세요").status == "ANSWER"
    assert "time_dimension" not in d_default.state()["previous_origins"]
