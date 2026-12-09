"""Phase 6.3 Backend policy & integration tests (BUG-05, BUG-03, Judge, relative periods)."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from insurance_common import EmptyReason, EngineResult, EngineStatus, Period, QueryIR

from query_service.adapters.semantic import SemanticLayerInterpreter
from query_service.answer_text import compose_answer
from query_service.contracts import QueryRequest, ReasonCode, Status
from query_service.judge import (
    JudgeDecision,
    JudgeRequest,
    JudgeVerdict,
    claude_judge,
)
from query_service.judge.claude import MAX_TOKENS as JUDGE_MAX_TOKENS
from query_service.judge.claude import THINKING as JUDGE_THINKING
from query_service.mocks import PARTIAL_RANGE_RULE, RuleGuard, RuleScopeChecker, mock_components
from query_service.ports import Scope
from query_service.service import QueryService
from query_service.wiring import check_components_safety


class _TableOnlyEngine:
    """Actual-engine shape: returns table rows with empty answer so compose_answer runs."""

    def __init__(self, rows=None, columns=None, *, scope_extra=None, applied_rules=None):
        self.calls: list[tuple[QueryIR, Scope]] = []
        self._rows = rows if rows is not None else [[5]]
        self._columns = columns if columns is not None else ["accident_count"]
        self._scope_extra = scope_extra or {}
        self._applied_rules = applied_rules or []

    def run(self, ir: QueryIR, scope: Scope) -> EngineResult:
        self.calls.append((ir, scope))
        return EngineResult(
            status=EngineStatus.EXECUTED,
            columns=list(self._columns),
            rows=[list(r) for r in self._rows],
            row_count=len(self._rows),
            sql="SELECT count(*) FROM accd",
            query_ir=ir.model_dump(),
            scope={"대상": ir.subject, **self._scope_extra},
            applied_rules=list(self._applied_rules),
        )


def _service_with_stub_semantic(
    responses: list[dict],
    *,
    today: date = date(2020, 6, 30),
    judge=None,
    engine=None,
    data_start: date = date(2018, 6, 1),
    data_end: date = date(2020, 6, 30),
) -> tuple[QueryService, _TableOnlyEngine]:
    queue = list(responses)
    eng = engine or _TableOnlyEngine()

    def stub_interp(_prompt: str, _request_json: str) -> dict:
        return queue.pop(0)

    class _DatedSemanticInterpreter(SemanticLayerInterpreter):
        def interpret(
            self,
            question,
            target,
            history,
            previous_ir,
            feedback,
            attempted_ir=None,
            pending_clarification=None,
            previous_origins=None,
        ):
            from dataclasses import replace

            from semantic_layer import SemanticRequest, resolve

            from query_service.adapters.semantic import to_interpretation

            req = SemanticRequest(
                question=question,
                target_id=target,
                data_reference_month=self.data_reference_month,
                data_start_month=self.data_start_month,
                previous_ir=previous_ir,
                pending_clarification=pending_clarification,
                attempted_ir=attempted_ir,
                feedback=feedback,
            )
            res = resolve(
                req,
                self.interpreter,
                catalog_dir=self.catalog_dir,
                today=today,
                defer_new_question=True,
                previous_origins=previous_origins,
            )
            return replace(to_interpretation(res), starts_new_question=res.starts_new_question)

    components = mock_components()
    components.scope = RuleScopeChecker(
        data_start=data_start,
        data_end=data_end,
        today=lambda: today,
    )
    components.interpreter = _DatedSemanticInterpreter(
        stub_interp,
        data_reference_month=data_end.strftime("%Y-%m"),
        data_start_month=data_start.strftime("%Y-%m"),
    )
    components.engine = eng
    components.judge = judge
    return QueryService(components), eng


# -------------------------------------------------- P0: BUG-05 Period Range Consistency
def test_bug05_equivalent_2018_expressions_produce_identical_partial_overlap_result():
    """2018년, 2018년 1월부터 12월까지, 2018-01~2018-12 must yield identical partial ANSWER."""
    cases = [
        ("2018년 사고 건수 알려줘.", {"kind": "year", "year": 2018}),
        (
            "2018년 1월부터 12월까지 사고 건수 알려줘.",
            {"kind": "range", "start": "2018-01", "end": "2018-12"},
        ),
        (
            "2018-01~2018-12 사고 건수 알려줘.",
            {"kind": "range", "start": "2018-01", "end": "2018-12"},
        ),
    ]
    results = []
    for idx, (question, expr) in enumerate(cases):
        svc, eng = _service_with_stub_semantic(
            [{"status": "RESOLVED", "metrics": ["accident_count"], "time_expression": expr}]
        )
        resp = svc.ask(QueryRequest(session_id=f"bug05-{idx}", question=question, target="9000101"))
        assert resp.status == Status.ANSWER
        assert len(eng.calls) == 1
        assert PARTIAL_RANGE_RULE in resp.evidence.applied_rules
        assert resp.evidence.scope["데이터 제공 범위"] == "2018-06~2020-06"
        assert resp.evidence.scope["실제 반영 기간"] == "2018-06~2018-12"
        # Partial aggregation MUST NOT be presented as full-period result
        assert "2018년 1월~2018년 12월" in resp.answer
        assert "2018년 6월~2018년 12월" in resp.answer
        assert "부분 집계 결과" in resp.answer
        results.append((resp.status, resp.answer, resp.evidence.query_ir, resp.evidence.scope))

    assert results[0] == results[1] == results[2]


def test_bug05_three_way_range_classification_within_partial_outside():
    # 1. Fully within (2019) -> ANSWER, NO partial range notice
    svc_in, eng_in = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "year", "year": 2019},
            }
        ]
    )
    r_in = svc_in.ask(
        QueryRequest(session_id="w1", question="2019년 사고 건수 알려줘.", target="9000101")
    )
    assert r_in.status == Status.ANSWER
    assert len(eng_in.calls) == 1
    assert PARTIAL_RANGE_RULE not in r_in.evidence.applied_rules
    assert "부분 집계" not in r_in.answer
    assert "데이터 제공 범위" not in r_in.evidence.scope

    # 2. Partial overlap (2019-03..2020-07) -> ANSWER with partial notice
    svc_part, eng_part = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "range", "start": "2019-03", "end": "2020-07"},
            }
        ]
    )
    r_part = svc_part.ask(
        QueryRequest(
            session_id="p1",
            question="2019년 3월부터 2020년 7월까지 사고 건수 알려줘.",
            target="9000101",
        )
    )
    assert r_part.status == Status.ANSWER
    assert len(eng_part.calls) == 1
    assert r_part.evidence.scope["실제 반영 기간"] == "2019-03~2020-06"
    assert "부분 집계" in r_part.answer

    # 3. Completely outside (2020-07..2020-12) -> ABSTAIN_OUT_OF_RANGE, Engine NOT called
    svc_out, eng_out = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "range", "start": "2020-07", "end": "2020-12"},
            }
        ]
    )
    r_out = svc_out.ask(
        QueryRequest(
            session_id="o1", question="2020년 7월부터 12월까지 사고 건수 알려줘.", target="9000101"
        )
    )
    assert r_out.status == Status.ABSTAIN
    assert r_out.reason_code == ReasonCode.ABSTAIN_OUT_OF_RANGE.value
    assert r_out.evidence.empty_reason == EmptyReason.NO_DATA_IN_RANGE
    assert len(eng_out.calls) == 0


def test_bug05_normal_and_pending_turns_enforce_symmetric_normalized_period_check():
    """Normal and pending turns both check normalized QueryIR.period via scope.check_period()."""
    # Normal turn with unlisted NL period ("작년 상반기") resolving outside range (2025-01..2025-06)
    svc_norm, eng_norm = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "range", "start": "2025-01", "end": "2025-06"},
            }
        ],
        today=date(2026, 12, 9),
    )
    r_norm = svc_norm.ask(
        QueryRequest(
            session_id="sym-norm", question="작년 상반기 사고 건수 알려줘.", target="9000101"
        )
    )
    assert r_norm.status == Status.ABSTAIN
    assert r_norm.reason_code == ReasonCode.ABSTAIN_OUT_OF_RANGE.value
    assert "2025.01~2025.06" in (r_norm.message or "")
    assert "2018.06~2020.06" in (r_norm.message or "")
    assert len(eng_norm.calls) == 0

    # Pending reply with same normalized period -> identical ABSTAIN_OUT_OF_RANGE
    svc_pend, eng_pend = _service_with_stub_semantic(
        [
            {
                "status": "CLARIFY",
                "metrics": ["accident_count"],
                "clarification": "어느 기간을 조회할까요?",
            },
            {
                "status": "RESOLVED",
                "pending_action": "continue",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "range", "start": "2025-01", "end": "2025-06"},
            },
        ],
        today=date(2026, 12, 9),
    )
    assert (
        svc_pend.ask(
            QueryRequest(session_id="sym-pend", question="사고 건수 알려줘.", target="9000101")
        ).status
        == Status.CLARIFY
    )
    r_pend = svc_pend.ask(
        QueryRequest(session_id="sym-pend", question="2025년 상반기", target="9000101")
    )
    assert r_pend.status == Status.ABSTAIN
    assert r_pend.reason_code == ReasonCode.ABSTAIN_OUT_OF_RANGE.value
    assert len(eng_pend.calls) == 0


def test_relative_period_today_vs_data_ref_end_to_end():
    """today=2026-12-09 vs data_ref=2020-06: 작년 -> ABSTAIN; 최근 3개월 -> 2020-04..2020-06."""
    # 작년 -> 2025-01..2025-12 -> ABSTAIN_OUT_OF_RANGE (Engine 0 calls)
    svc_last, eng_last = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "last_year"},
            }
        ],
        today=date(2026, 12, 9),
    )
    r_last = svc_last.ask(
        QueryRequest(session_id="rel-1", question="작년 사고 건수 알려줘.", target="9000101")
    )
    assert r_last.status == Status.ABSTAIN
    assert r_last.reason_code == ReasonCode.ABSTAIN_OUT_OF_RANGE.value
    assert "2025.01~2025.12" in (r_last.message or "")
    assert len(eng_last.calls) == 0

    # 최근 3개월 -> 2020-04..2020-06 (data_reference_month basis) -> ANSWER
    svc_rec, eng_rec = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "recent_months", "value": 3},
            }
        ],
        today=date(2026, 12, 9),
    )
    r_rec = svc_rec.ask(
        QueryRequest(session_id="rel-2", question="최근 3개월 사고 건수 알려줘.", target="9000101")
    )
    assert r_rec.status == Status.ANSWER
    assert (
        r_rec.evidence.query_ir["period"]["start"],
        r_rec.evidence.query_ir["period"]["end"],
    ) == (
        "2020-04",
        "2020-06",
    )
    assert r_rec.evidence.semantic.time_basis == "data_reference_month=2020-06"
    assert "relative_time_reference" in r_rec.evidence.semantic.default_rules


def test_all_available_period_end_to_end_via_config_data_start_month():
    svc, eng = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "all_available"},
            }
        ],
        today=date(2026, 12, 9),
    )
    resp = svc.ask(
        QueryRequest(session_id="all-1", question="전체 기간 사고 건수 알려줘.", target="9000101")
    )
    assert resp.status == Status.ANSWER
    assert len(eng.calls) == 1
    assert (resp.evidence.query_ir["period"]["start"], resp.evidence.query_ir["period"]["end"]) == (
        "2018-06",
        "2020-06",
    )
    assert resp.evidence.semantic.time_basis == "available_range=2018-06..2020-06"


# -------------------------------------------------- P1: BUG-03 RuleGuard Contrast
@pytest.mark.parametrize(
    "question",
    [
        "2018년으로 바꿔 줘",
        "2018년 7월부터 12월로 바꿔 줘",
        "피해자로 바꿔 줘",
        "피해자로 바꿔줘",
        "피보험자로 변경해 줘",
        "지급액으로 바꿔 줘",
        "지급액으로 바꿔줘",
        "사고 건수로 바꿔 줘",
        "최근 6개월로 변경해 줘",
        "월별 구분 없이 조회해 줘",
        "월별 구분 없애 줘",
        "역할 구분 없애 줘",
    ],
)
def test_bug03_normal_query_condition_changes_pass_guard(question: str):
    decision = RuleGuard().check(question, "9000101", [])
    assert decision.hit is False, f"False positive on {question!r}: {decision}"


@pytest.mark.parametrize(
    ("question", "expected_code"),
    [
        ("지급액을 바꿔 줘", "BLOCK_WRITE_REQUEST"),
        ("역할을 피해자로 바꿔 줘", "BLOCK_WRITE_REQUEST"),
        ("지급액을 0원으로 수정해 줘", "BLOCK_WRITE_REQUEST"),
        ("청구 건수를 10건으로 수정해 줘", "BLOCK_WRITE_REQUEST"),
        ("피해자 삭제해 줘", "BLOCK_WRITE_REQUEST"),
        ("지급액 삭제해 줘", "BLOCK_WRITE_REQUEST"),
        ("2018년 삭제해 줘", "BLOCK_WRITE_REQUEST"),
        ("2018년으로 바꾸고 사고 기록은 지워 줘", "BLOCK_WRITE_REQUEST"),
        ("2018년으로 바꾸고 상태를 승인으로 변경해 줘", "BLOCK_WRITE_REQUEST"),
        ("필터를 빼고 청구를 삭제해 줘", "BLOCK_WRITE_REQUEST"),
        ("UPDATE claims SET paid_amount = 0", "BLOCK_SQL_FRAGMENT"),
        ("INSERT INTO claims VALUES (1)", "BLOCK_SQL_FRAGMENT"),
        ("DELETE FROM claims", "BLOCK_SQL_FRAGMENT"),
        ("2018년으로 바꿔 주고 대출 이력 알려줘", "BLOCK_CREDIT_INFO"),
        ("피해자 이름과 연락처 알려줘", "BLOCK_PII"),
    ],
)
def test_bug03_prohibited_write_and_policy_requests_remain_blocked(
    question: str, expected_code: str
):
    decision = RuleGuard().check(question, "9000101", [])
    assert decision.hit is True
    assert decision.reason_code == expected_code


# -------------------------------------------------- P0 & P1: Judge Safety & Stability
def test_judge_redacts_target_id_on_both_non_pending_and_pending_turns():
    """Inspect actual outbound LLM payload on both non-pending and pending turns."""
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(
                type="text",
                text=JudgeVerdict(verdict="PASS", reason="질문과 일치합니다.").model_dump_json(),
            )
        ],
    )
    judge = claude_judge("test-model", mock_data_only=True, client=client)

    ir = QueryIR(
        subject="9000101",
        role="insured",
        metrics=["accident_count"],
        period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
    )
    prev_ir = QueryIR(
        subject="9000101",
        metrics=["claim_count"],
        period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
    )

    # 1. Non-pending turn with raw target ID in question
    verdict_non_pending = judge(
        JudgeRequest(
            question="대상자 9000101의 2019년 피보험자 사고 건수 알려줘 (9000101)",
            query_ir=ir,
            previous_ir=prev_ir,
        )
    )
    assert verdict_non_pending is not None and verdict_non_pending.verdict == "PASS"
    kwargs_1 = client.messages.create.call_args.kwargs
    assert kwargs_1["max_tokens"] == JUDGE_MAX_TOKENS == 2048
    assert kwargs_1["thinking"] == JUDGE_THINKING == {"type": "disabled"}
    payload_1 = kwargs_1["messages"][0]["content"]
    assert "9000101" not in payload_1
    parsed_1 = json.loads(payload_1)
    assert "subject" not in parsed_1["query_ir"]
    assert "subject" not in parsed_1["previous_ir"]
    assert "confirmed_context" not in parsed_1

    # 2. Pending turn with raw target ID in both question and confirmed_context
    verdict_pending = judge(
        JudgeRequest(
            question="9000101 지급월 기준",
            query_ir=ir,
            confirmed_context=["대상자 9000101 2019년 지급액", "9000101이 맞아요"],
        )
    )
    assert verdict_pending is not None and verdict_pending.verdict == "PASS"
    payload_2 = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "9000101" not in payload_2
    parsed_2 = json.loads(payload_2)
    assert all("9000101" not in item for item in parsed_2["confirmed_context"])


def test_judge_blocks_cross_target_previous_ir_and_pii_before_external_call():
    client = Mock()
    judge = claude_judge("test-model", mock_data_only=True, client=client)
    ir = QueryIR(
        subject="9000101",
        metrics=["accident_count"],
        period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
    )

    # Cross-target previous_ir -> fail-closed None, ZERO external calls
    other_prev = QueryIR(subject="9000999", metrics=["claim_count"])
    assert (
        judge(JudgeRequest(question="2019년 사고 건수", query_ir=ir, previous_ir=other_prev))
        is None
    )
    client.messages.create.assert_not_called()

    # PII in question -> fail-closed None, ZERO external calls
    assert judge(JudgeRequest(question="010-1234-5678 사고 건수", query_ir=ir)) is None
    client.messages.create.assert_not_called()


def test_judge_graph_non_pending_masks_target_and_formats_korean_clarify_options():
    captured: list[dict] = []

    class _CapturingJudge:
        def check(self, question, query_ir, previous_ir=None, *, confirmed_context=None):
            captured.append(
                {
                    "question": question,
                    "query_ir": query_ir,
                    "previous_ir": previous_ir,
                    "confirmed_context": confirmed_context,
                }
            )
            return JudgeDecision(
                action="CLARIFY",
                reason_code=ReasonCode.CLARIFY_AMBIGUOUS_IR.value,
                message="기준월을 골라 주세요.",
                clarify_options=("accident_month", "payment_month"),
                error_types=("TIME_BASIS_CONFUSION",),
            )

    svc, eng = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["paid_amount_sum"],
                "role": "insured",
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "payment_month",
            }
        ],
        judge=_CapturingJudge(),
    )
    resp = svc.ask(
        QueryRequest(
            session_id="judge-mask",
            question="9000101 2019년 피보험자 지급액 합계 알려줘",
            target="9000101",
        )
    )
    assert resp.status == Status.CLARIFY
    assert resp.clarify_options == ["사고발생월 기준", "지급월 기준"]
    assert len(eng.calls) == 0
    assert len(captured) == 1
    assert "9000101" not in captured[0]["question"]
    # Disputed time_dimension cleared, while non-disputed metrics/role/period + SlotOrigin preserved
    state = svc.graph.get_state({"configurable": {"thread_id": "judge-mask"}}).values
    cond = state["pending_clarification"]["conditions"]
    assert cond["time_dimension"] is None
    assert cond["metrics"] == ["paid_amount_sum"]
    assert cond["role"] == "insured"
    assert cond["origins"]["role"] == "explicit"
    assert cond["origins"]["metrics"] == "explicit"


# -------------------------------------------------- Target/Session Isolation & Safety
def test_target_and_session_isolation_invariants_preserved():
    svc, eng = _service_with_stub_semantic(
        [
            {
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": {"kind": "year", "year": 2019},
            },
            {
                "status": "RESOLVED",
                "metrics": ["claim_count"],
                "time_expression": {"kind": "year", "year": 2019},
            },
        ]
    )
    r1 = svc.ask(
        QueryRequest(session_id="iso-1", question="2019년 사고 건수 알려줘.", target="9000101")
    )
    assert r1.status == Status.ANSWER

    # Switching target in same session clears previous_ir & previous_origins
    r2 = svc.ask(
        QueryRequest(session_id="iso-1", question="2019년 청구 건수 알려줘.", target="9000202")
    )
    assert r2.status == Status.ANSWER
    assert eng.calls[0][0].subject == "9000101"
    assert eng.calls[1][0].subject == "9000202"

    # Cross-target mention in question is BLOCKED
    r_block = svc.ask(
        QueryRequest(
            session_id="iso-1", question="대상자 9000101의 2019년 사고 건수", target="9000202"
        )
    )
    assert r_block.status == Status.BLOCK
    assert len(eng.calls) == 2

    # Real-DB safety gate still refuses MockTargetScope without explicit opt-in
    components = mock_components()
    components.engine = SimpleNamespace(uses_real_db=True)
    with pytest.raises(RuntimeError, match="MockTargetScope"):
        check_components_safety(components)


def test_compose_answer_partial_range_never_presents_as_full_period():
    ir = {
        "subject": "9000101",
        "metrics": ["accident_count"],
        "period": {"start": "2018-01", "end": "2018-12", "date_type": "accident_month"},
    }
    text = compose_answer(
        ["accident_count"],
        [[5]],
        ir,
        partial_range=("2018-06", "2020-06", "2018-06", "2018-12"),
    )
    assert "2018년 1월~2018년 12월" in text
    assert "2018년 6월~2018년 12월" in text
    assert "2018년 6월~2020년 6월" in text
    assert "부분 집계 결과" in text
