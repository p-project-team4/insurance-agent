"""Offline graph → semantic → normalization → engine tests for issue 42."""

import json
import re
from unittest.mock import Mock

import pytest

from query_service.adapters.semantic import SemanticLayerInterpreter
from query_service.contracts import QueryRequest
from query_service.mocks import mock_components
from query_service.ports import Decision
from query_service.service import QueryService


def year(value):
    return {"kind": "year", "year": value}


class Dialogue:
    def __init__(self, *intents, detector=None, interpreter=None, target_scope=None, judge=None):
        components = mock_components()
        self.requests = []
        self.intents = iter(intents)
        components.interpreter = SemanticLayerInterpreter(interpreter or self.interpret)
        components.judge = judge
        if target_scope is not None:
            components.target_scope = target_scope
        if detector:
            components.clarify = detector
        self.engine = Mock(wraps=components.engine)
        components.engine = self.engine
        self.service = QueryService(components)

    def interpret(self, prompt, request_json):
        self.requests.append(json.loads(request_json))
        return next(self.intents)

    def ask(self, question, target="101", session="demo"):
        return self.service.ask(QueryRequest(session_id=session, question=question, target=target))

    def state(self):
        return self.service.graph.get_state({"configurable": {"thread_id": "demo"}}).values


CLAIM = {"status": "RESOLVED", "metrics": ["claim_count"], "time_expression": year(2019)}
PAYMENT = {
    "status": "CLARIFY",
    "clarification": "관련 청구에 기록된 지급액 합계로 조회할까요?",
    "time_expression": year(2018),
}
ACCEPT = {"status": "RESOLVED", "pending_action": "continue", "metrics": ["paid_amount_sum"]}


@pytest.mark.parametrize("reply", ["네", "관련 청구에 기록된 지급액 합계 기준으로 조회해 주세요"])
def test_payment_confirmation_supersedes_last_answer(reply):
    d = Dialogue(CLAIM, PAYMENT, ACCEPT)
    previous = d.ask("2019년 청구 건수는?").evidence.query_ir
    stop = d.ask("2018년에 직접 수령한 보험금은?")
    assert stop.status == "CLARIFY" and stop.evidence.query_ir is None
    assert d.engine.run.call_count == 1
    assert d.state()["previous_ir"] == previous
    result = d.ask(reply)
    assert result.status == "ANSWER"
    ir = result.evidence.query_ir
    assert ir["period"]["start"] == "2018-01" and ir["period"]["end"] == "2018-12"
    assert ir["metrics"] == ["paid_amount_sum"]
    assert d.requests[-1]["previous_ir"] is None
    assert d.state()["pending_clarification"] is None
    assert d.state()["previous_ir"] == ir


def test_period_only_after_python_clarification_preserves_other_slots():
    d = Dialogue(
        CLAIM,
        {
            "status": "RESOLVED",
            "metrics": ["accident_count"],
            "role": "victim",
            "group_by": ["accident_month"],
        },
        {"status": "RESOLVED", "pending_action": "continue", "time_expression": year(2018)},
    )
    d.ask("2019년 청구는?")
    assert d.ask("피해자 역할의 월별 사고 건수는?").status == "CLARIFY"
    result = d.ask("2018년")
    assert result.status == "ANSWER"
    assert result.evidence.query_ir == {
        "subject": "101",
        "role": "victim",
        "metrics": ["accident_count"],
        "dimensions": [],
        "group_by": ["accident_month"],
        "period": {"date_type": "accident_month", "start": "2018-01", "end": "2018-12"},
    }


@pytest.mark.parametrize("choice", ["2번", "두 번째", "지급월 기준"])
def test_repeat_and_choose_without_executing_intermediate_ir(choice):
    options = ["사고월 기준", "지급월 기준"]
    d = Dialogue(
        PAYMENT,
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "clarification": "어느 시점을 기준으로 볼까요?",
            "clarify_options": options,
            "role": "insured",
            "metrics": ["paid_amount_sum"],
        },
        {"status": "RESOLVED", "time_dimension": "payment_month"},
    )
    original = "2018년 지급액 합계는?"
    d.ask(original)
    assert d.ask("피보험자로만").clarify_options == options
    assert d.ask("네").clarify_options == options
    assert d.ask("9번").clarify_options == options
    d.engine.run.assert_not_called()
    result = d.ask(choice)
    assert result.status == "ANSWER"
    assert result.evidence.query_ir["role"] == "insured"
    assert result.evidence.query_ir["period"] == {
        "start": "2018-01",
        "end": "2018-12",
        "date_type": "payment_month",
    }
    request = d.requests[-1]
    assert request["question"] == options[1]
    pending = request["pending_clarification"]
    assert pending["original_question"] == original
    assert pending["exchanges"][0]["reply"] == "피보험자로만"


def test_personal_receipt_requires_explicit_scope_consent_across_role_and_basis_replies():
    """Negative & positive regression for payment_attribution_scope across pending turns."""
    options = ["사고월 기준", "지급월 기준"]
    d = Dialogue(
        PAYMENT,
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "clarification": "어느 시점을 기준으로 볼까요?",
            "clarify_options": options,
            "role": "insured",
            "metrics": ["paid_amount_sum"],
        },
        {"status": "RESOLVED", "time_dimension": "payment_month"},
        ACCEPT,
    )
    assert d.ask("2018년에 직접 받은 금액은?").status == "CLARIFY"
    assert d.ask("피보험자로만").status == "CLARIFY"
    # Choosing basis alone must NOT execute without scope consent.
    basis_turn = d.ask("2번")
    assert basis_turn.status == "CLARIFY"
    d.engine.run.assert_not_called()
    assert d.state()["pending_clarification"]["conditions"]["needs_payment_scope_consent"] is True
    # Only after explicit consent does Engine run with role + payment_month preserved.
    final = d.ask("네")
    assert final.status == "ANSWER"
    assert d.engine.run.call_count == 1
    assert final.evidence.query_ir["role"] == "insured"
    assert final.evidence.query_ir["period"] == {
        "start": "2018-01",
        "end": "2018-12",
        "date_type": "payment_month",
    }


@pytest.mark.parametrize("reply", ["아니요", "취소", "이번 조회는 그만할게"])
def test_cancel_discards_pending_keeps_previous_success(reply):
    d = Dialogue(
        CLAIM, PAYMENT, {"status": "ABSTAIN", "pending_action": "cancel", "reason": "취소"}
    )
    previous = d.ask("2019년 청구 건수는?").evidence.query_ir
    d.ask("2018년 수령액은?")
    assert d.ask(reply).status == "ABSTAIN"
    assert d.state()["pending_clarification"] is None
    assert d.state()["previous_ir"] == previous
    assert d.ask("네").status == "ABSTAIN"
    assert d.engine.run.call_count == 1


def test_new_independent_question_gets_its_own_clarification_and_retry():
    d = Dialogue(
        CLAIM,
        PAYMENT,
        {"status": "RESOLVED", "pending_action": "new_question", "metrics": ["paid_amount_sum"]},
        {"status": "RESOLVED", "metrics": ["unknown"]},
        {"status": "RESOLVED", "metrics": ["accident_count"]},
        {"status": "RESOLVED", "pending_action": "continue", "time_expression": year(2020)},
    )
    d.ask("2019년 청구 건수는?")
    d.ask("2018년 수령액은?")
    new = "사고는 몇 건 있었어?"
    assert d.ask(new).status == "CLARIFY"
    assert d.state()["pending_clarification"]["original_question"] == new
    assert d.state()["pending_clarification"]["exchanges"] == []
    assert d.requests[-2]["pending_clarification"] is None
    assert d.requests[-1]["attempted_ir"]["metrics"] == ["unknown"]
    assert d.requests[-1]["previous_ir"] is None
    result = d.ask("2020년")
    assert result.status == "ANSWER"
    assert result.evidence.query_ir["metrics"] == ["accident_count"]


def test_retry_preserves_pending_context_until_answer():
    d = Dialogue(CLAIM, PAYMENT, dict(ACCEPT, metrics=["unknown"]), ACCEPT)
    d.ask("2019년 청구 건수는?")
    d.ask("2018년 수령액은?")
    assert d.ask("네").status == "ANSWER"
    first, retry = d.requests[-2:]
    assert first["pending_clarification"] == retry["pending_clarification"]
    assert retry["previous_ir"] is None and retry["feedback"]
    assert retry["attempted_ir"]["metrics"] == ["unknown"]


def test_sessions_and_target_switch_including_switch_back():
    d = Dialogue(CLAIM, PAYMENT, CLAIM)
    d.ask("2019년 청구 건수는?")
    d.ask("2018년 수령액은?")
    assert d.ask("네", session="other").status == "ABSTAIN"
    assert d.state()["pending_clarification"]
    assert d.ask("네", target="102").status == "ABSTAIN"
    assert d.state()["pending_clarification"] is None and d.state()["previous_ir"] is None
    assert d.ask("네").status == "ABSTAIN"
    assert d.ask("2019년 청구 건수는?").status == "ANSWER"
    assert d.requests[-1]["previous_ir"] is None


def test_detector_options_reach_semantic_layer_and_engine_scope():
    d = Dialogue(
        {
            "status": "RESOLVED",
            "metrics": ["accident_count"],
            "role": "insured",
            "time_expression": year(2019),
        }
    )
    original = "2019년 가해자 사고는?"
    options = d.ask(original).clarify_options
    assert len(options) == 2
    assert d.ask("1번").status == "ANSWER"
    assert d.requests[-1]["question"] == options[0]
    assert d.requests[-1]["pending_clarification"]["original_question"] == original
    assert d.engine.run.call_args.args[1].allowed_join_sns == {101}


@pytest.mark.parametrize(
    ("first", "follow", "expected"),
    [
        ("2018년", "3월", "ABSTAIN_OUT_OF_RANGE"),
        ("신용", "정보", "BLOCK_CREDIT_INFO"),
        ("2018년", "대상자 102의 지급액", "BLOCK_SEMANTIC"),
    ],
)
def test_policy_checks_combined_question_before_interpretation(first, follow, expected):
    d = Dialogue(PAYMENT)
    assert d.ask(first).status == "CLARIFY"
    result = d.ask(follow)
    assert result.reason_code == expected
    d.engine.run.assert_not_called()
    assert len(d.requests) == 1
    assert d.state()["pending_clarification"] is None


def test_proposed_option_is_subject_to_guard():
    detector = Mock()
    detector.check.return_value = Decision(
        True, message="어느 항목인가요?", clarify_options=["청구 건수", "신용 정보"]
    )
    d = Dialogue(detector=detector)
    assert d.ask("항목을 골라 볼게").status == "CLARIFY"
    assert d.ask("2번").reason_code == "BLOCK_CREDIT_INFO"
    d.engine.run.assert_not_called()


def test_regression_when_clarification_has_only_natural_language():
    """A legacy CLARIFY producer can supply just the clarification sentence."""
    requests = []

    def interpret(prompt, request_json):
        req = json.loads(request_json)
        requests.append(req)
        if len(requests) == 1:
            return CLAIM
        if len(requests) == 2:
            return {"status": "CLARIFY", "clarification": PAYMENT["clarification"]}
        pending = req.get("pending_clarification")
        if pending:
            match = re.search(r"(\d{4})년", pending["original_question"])
            assert match
            return dict(ACCEPT, time_expression=year(int(match[1])))
        return {
            "status": "RESOLVED",
            "metrics": ["paid_amount_sum"],
            "time_expression": {"kind": "inherit"},
        }

    d = Dialogue(interpreter=interpret)
    assert d.ask("2019년 청구 건수는?").status == "ANSWER"
    assert d.ask("2018년에 직접 수령한 보험금은?").status == "CLARIFY"
    answer = d.ask("관련 청구에 기록된 지급액 합계 기준으로 조회해 주세요")
    assert answer.status == "ANSWER"
    assert answer.evidence.query_ir["period"]["start"] == "2018-01"


def test_plain_confirmation_does_not_overwrite_explicit_conditions_with_stale_output():
    d = Dialogue(CLAIM, PAYMENT, dict(ACCEPT, time_expression=year(2019)))
    d.ask("2019년 청구 건수는?")
    d.ask("2018년 직접 수령액은?")
    result = d.ask("네")
    assert result.evidence.query_ir["period"]["start"] == "2018-01"


def test_explicit_correction_can_replace_period_and_drop_group():
    d = Dialogue(
        dict(PAYMENT, group_by=["payment_month"]),
        dict(
            ACCEPT, time_expression=year(2019), changed_conditions=["time_expression", "group_by"]
        ),
    )
    d.ask("2018년 직접 받은 금액은 월별로 얼마야?")
    result = d.ask("그 기준으로 기간은 2019년, 월 구분 없이")
    assert result.evidence.query_ir["period"]["start"] == "2019-01"
    assert result.evidence.query_ir["group_by"] == []


@pytest.mark.parametrize("fresh", [True, False])
def test_detector_and_semantic_clarify_share_original_question(fresh):
    follow = "2019년 가해자 사고는?" if fresh else "가해자 역할만"
    action = "new_question" if fresh else "continue"
    d = Dialogue(PAYMENT, dict(ACCEPT, pending_action=action), CLAIM)
    original = "2018년 직접 수령한 금액은?"
    d.ask(original)
    stop = d.ask(follow)
    assert stop.reason_code == "CLARIFY_UNDEFINED_ROLE"
    assert d.state()["pending_clarification"]["original_question"] == (
        follow if fresh else original
    )
    assert len(stop.clarify_options) == 2
    d.engine.run.assert_not_called()


def test_engine_clarify_does_not_checkpoint_candidate_ir():
    from query_service.ports import EngineResult

    d = Dialogue(CLAIM, ACCEPT)
    d.engine.run.return_value = EngineResult(status="CLARIFY", message="다른 기준으로 조회할까요?")
    assert d.ask("2019년 청구 건수는?").status == "CLARIFY"
    state = d.state()
    assert state["query_ir"] is None and state.get("previous_ir") is None
    assert "query_ir" not in state["pending_clarification"]
    assert state["pending_clarification"]["prompt"]["message"] == "다른 기준으로 조회할까요?"


def test_only_the_chosen_option_is_considered():
    """for_choice isolates only the selected option across match, mismatch, and block paths."""
    options = ["청구 건수", "신용 정보"]

    # 1. Chosen option ('청구 건수') + matching interpretation -> ANSWER ('신용 정보' excluded).
    matched = Dialogue(
        dict(PAYMENT, clarify_options=options),
        {"status": "RESOLVED", "pending_action": "continue", "metrics": ["claim_count"]},
    )
    matched.ask("2018년 지급액은?")
    ans = matched.ask("1번")
    assert ans.status == "ANSWER"
    assert matched.engine.run.call_count == 1
    assert matched.requests[-1]["question"] == "청구 건수"
    assert matched.requests[-1]["pending_clarification"]["prompt"]["options"] == ["청구 건수"]
    ir = matched.engine.run.call_args.args[0]
    assert (ir.subject, ir.role, ir.metrics, ir.dimensions, ir.group_by) == (
        "101",
        None,
        ["claim_count"],
        [],
        [],
    )
    assert (ir.period.date_type, ir.period.start, ir.period.end) == (
        "accident_month",
        "2018-01",
        "2018-12",
    )

    # 2. Chosen option ('청구 건수') + conflicting candidate -> CLARIFY (never silent wrong metric).
    mismatched = Dialogue(dict(PAYMENT, clarify_options=options), ACCEPT)
    mismatched.ask("2018년 지급액은?")
    stop = mismatched.ask("1번")
    assert stop.status == "CLARIFY"
    assert stop.evidence.query_ir is None
    mismatched.engine.run.assert_not_called()
    cond = mismatched.state()["pending_clarification"]["conditions"]
    assert cond["metrics"] == []
    assert cond["needs_metric_confirmation"] is True
    assert cond["metric_evidence_start"] == 2

    # 3. Forbidden option ('신용 정보') -> BLOCK before interpreter or engine.
    blocked = Dialogue(dict(PAYMENT, clarify_options=options), ACCEPT)
    blocked.ask("2018년 지급액은?")
    deny = blocked.ask("2번")
    assert deny.status == "BLOCK"
    assert deny.reason_code == "BLOCK_CREDIT_INFO"
    assert deny.evidence.query_ir is None
    blocked.engine.run.assert_not_called()
    assert len(blocked.requests) == 1
    assert blocked.state()["pending_clarification"] is None


def test_resolved_month_from_separate_turns_runs_through_existing_scope():
    d = Dialogue(
        PAYMENT,
        dict(
            ACCEPT,
            time_expression={"kind": "month", "month": "2018-03"},
            changed_conditions=["time_expression"],
        ),
    )
    d.ask("2018년 직접 수령한 보험금은?")
    assert d.ask("그 기준으로 3월만").reason_code == "ABSTAIN_OUT_OF_RANGE"
    d.engine.run.assert_not_called()


def test_yes_cannot_supply_a_missing_period():
    d = Dialogue({"status": "RESOLVED", "metrics": ["claim_count"]})
    first = d.ask("청구가 몇 건이야?")
    again = d.ask("네")
    assert first.status == again.status == "CLARIFY"
    assert first.message == again.message
    assert len(d.requests) == 1
    assert not d.state()["pending_clarification"]["exchanges"]
    d.engine.run.assert_not_called()


def test_resolved_confirmation_still_needs_current_target_authorization():
    scope = Mock()
    scope.resolve.return_value = None
    d = Dialogue(PAYMENT, ACCEPT, target_scope=scope)
    d.ask("2018년 직접 수령한 보험금은?")
    assert d.ask("네").reason_code == "BLOCK_SCOPE_VIOLATION"
    scope.resolve.assert_called_once_with("101")
    d.engine.run.assert_not_called()
    assert d.state()["pending_clarification"] is None


def test_judge_clarification_resumes_through_semantic_and_judge():
    from query_service.judge import JudgeDecision

    judge = Mock()
    judge.check.side_effect = [
        JudgeDecision(action="PASS"),
        JudgeDecision(
            action="CLARIFY",
            reason_code="CLARIFY_AMBIGUOUS_IR",
            message="Which month basis?",
            clarify_options=("accident", "payment"),
        ),
        JudgeDecision(action="PASS"),
    ]
    d = Dialogue(
        CLAIM,
        dict(CLAIM, time_expression=year(2018)),
        dict(ACCEPT, time_expression=year(2018), time_dimension="payment_month"),
        judge=judge,
    )
    d.ask("2019년 청구 건수는?")
    original = "2018년 관련 청구 지급액은?"
    stop = d.ask(original)
    assert stop.reason_code == "CLARIFY_AMBIGUOUS_IR"
    assert stop.evidence.query_ir is None and d.engine.run.call_count == 1
    assert d.state()["pending_clarification"]["original_question"] == original
    answer = d.ask("2번")
    assert answer.status == "ANSWER"
    assert d.requests[-1]["question"] == "payment" and d.requests[-1]["previous_ir"] is None
    assert judge.check.call_args.args[2] is None
    assert judge.check.call_args.kwargs["confirmed_context"] == [original, "payment"]
    assert answer.evidence.query_ir["period"] == {
        "start": "2018-01",
        "end": "2018-12",
        "date_type": "payment_month",
    }
    assert d.state()["pending_clarification"] is None


def test_replacing_last_known_condition_with_a_question_drops_the_old_value():
    d = Dialogue(
        PAYMENT,
        {
            "status": "CLARIFY",
            "pending_action": "continue",
            "changed_conditions": ["time_expression"],
            "clarification": "어느 기간인가요?",
            "requires_input": True,
        },
    )
    d.ask("2018년 수령액은?")
    assert d.ask("그 기간은 빼고 새로 지정할게요").status == "CLARIFY"
    assert d.state()["pending_clarification"]["conditions"]["time_expression"] is None
    d.engine.run.assert_not_called()
