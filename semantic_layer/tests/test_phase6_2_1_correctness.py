"""Phase 6.2.1 regression tests: period consistency, C6 dimensions inherit, C1.T3/D1/D3 convergence, SlotOrigin, and 27-case live replay."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from insurance_common import QueryIR

from semantic_layer import SemanticRequest, resolve
from semantic_layer.clarification import ClarificationPrompt, PendingClarification
from semantic_layer.claude import _ClaudeIntent, claude_interpreter
from semantic_layer.grounding import CatalogGrounding
from semantic_layer.intent import CalendarYear, IntentConditions
from semantic_layer.service import BUNDLED_CATALOG, INSURANCE_CATALOG, load_catalog

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
PHASE6_2_REPLAY_PATH = FIXTURES_DIR / "phase6_2_claude_replay.json"
PHASE6_2_1_REPLAY_PATH = FIXTURES_DIR / "phase6_2_1_claude_replay.json"
EVAL_TODAY = date(2020, 6, 30)


def _load_fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_eval_cases(path: Path = PHASE6_2_REPLAY_PATH) -> dict[str, dict]:
    return {case["id"]: case for case in _load_fixture(path)["cases"]}


def _build_request(case: dict) -> tuple[SemanticRequest, Path]:
    inp = case["input"]
    catalog_dir = BUNDLED_CATALOG if inp["catalog"] == "bundled" else INSURANCE_CATALOG
    prev_ir = QueryIR.model_validate(inp["previous_ir"]) if inp["previous_ir"] else None
    pending = (
        PendingClarification.model_validate(inp["pending_clarification"])
        if inp["pending_clarification"]
        else None
    )
    req = SemanticRequest(
        question=inp["question"],
        target_id=inp["target_id"],
        data_reference_month=inp["data_reference_month"],
        previous_ir=prev_ir,
        pending_clarification=pending,
    )
    return req, catalog_dir


def _replay_case_pure(case: dict, *, today: date = EVAL_TODAY):
    """Deterministic wire + ContextResolver replay with zero anthropic SDK dependency."""
    req, catalog_dir = _build_request(case)
    raw_json = json.dumps(case["raw_output"], ensure_ascii=False)
    grounding = CatalogGrounding(load_catalog(catalog_dir))

    def pure_wire_interpreter(_prompt: str, request_json: str):
        parsed_req = SemanticRequest.model_validate_json(request_json)
        pending = parsed_req.pending_clarification
        return _ClaudeIntent.model_validate_json(raw_json, strict=True).to_domain(
            pending.conditions if pending else None,
            previous=parsed_req.previous_ir,
            question=parsed_req.question,
            grounding=grounding,
        )

    return resolve(req, pure_wire_interpreter, catalog_dir=catalog_dir, today=today)


def _replay_case_sdk(case: dict, *, today: date = EVAL_TODAY):
    """SDK-backed replay via claude_interpreter (requires optional anthropic dependency)."""
    req, catalog_dir = _build_request(case)
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason=case.get("stop_reason", "end_turn"),
        content=[
            SimpleNamespace(
                type="text",
                text=json.dumps(case["raw_output"], ensure_ascii=False),
            )
        ],
    )
    interp = claude_interpreter("offline-replay", mock_data_only=True, client=client)
    return resolve(req, interp, catalog_dir=catalog_dir, today=today)


# ---------------------------------------------------------------- P0: Period Consistency (Negative Controls)
@pytest.mark.parametrize(
    ("question", "model_expr", "expected_status"),
    [
        # Mandatory P0 reproduction cases (fresh turns)
        ("2019년 사고 건수 알려줘.", {"kind": "month", "month": "2020-06"}, "RETRY"),
        ("2019년 상반기 사고 건수 알려줘.", {"kind": "year", "year": 2019}, "RETRY"),
        ("2019년은 빼고 사고 건수 알려줘.", {"kind": "year", "year": 2019}, "CLARIFY"),
        ("2019년은 빼고 사고 건수 알려줘.", {"kind": "year", "year": 2018}, "CLARIFY"),
        ("2018년 말고 2019년 사고 건수 알려줘.", {"kind": "year", "year": 2018}, "RETRY"),
        # Additional negative controls
        (
            "2018년이 아니라 전체 기간으로 사고 건수 알려줘.",
            {"kind": "year", "year": 2018},
            "CLARIFY",
        ),
        ("2019년 1분기 사고 건수 알려줘.", {"kind": "year", "year": 2019}, "RETRY"),
        ("2019년 또는 2020년 사고 건수 알려줘.", {"kind": "year", "year": 2019}, "CLARIFY"),
        ("최근 6개월 사고 건수 알려줘.", {"kind": "year", "year": 2019}, "RETRY"),
        ("2019년 3월 한 달 전 사고 건수 알려줘.", {"kind": "month", "month": "2019-03"}, "CLARIFY"),
        ("2018년 말고 작년 상반기 사고 건수 알려줘.", {"kind": "year", "year": 2018}, "RETRY"),
        ("2018년 평균 지급액 말고 지급액 합계", {"kind": "month", "month": "2020-06"}, "RETRY"),
    ],
)
def test_period_consistency_blocks_contradictory_or_excluded_periods_fresh(
    question, model_expr, expected_status
):
    metric = "paid_amount_sum" if "지급액" in question else "accident_count"
    req = SemanticRequest(
        question=question, target_id="101", data_reference_month="2020-06"
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": [metric],
                "time_expression": model_expr,
            }
        ),
        today=EVAL_TODAY,
    )
    assert res.status == expected_status
    assert res.query_ir is None


@pytest.mark.parametrize(
    ("question", "model_expr", "expected_status"),
    [
        ("2018년으로 바꿔 줘", {"kind": "inherit"}, "RETRY"),
        ("2018년으로 바꿔 줘", {"kind": "year", "year": 2019}, "RETRY"),
        ("2019년 상반기로 바꿔 줘", {"kind": "year", "year": 2019}, "RETRY"),
        ("2019년은 빼고 사고 건수 알려줘.", {"kind": "year", "year": 2019}, "CLARIFY"),
        ("2019년은 빼고 사고 건수 알려줘.", {"kind": "inherit"}, "CLARIFY"),
        ("2018년 말고 2019년으로 바꿔 줘", {"kind": "year", "year": 2018}, "RETRY"),
    ],
)
def test_period_consistency_blocks_contradictions_on_followup(
    question, model_expr, expected_status
):
    prev = QueryIR(
        subject="101",
        metrics=["accident_count"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )
    req = SemanticRequest(
        question=question,
        target_id="101",
        data_reference_month="2020-06",
        previous_ir=prev,
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": ["accident_count"],
                "time_expression": model_expr,
            }
        ),
        today=EVAL_TODAY,
    )
    assert res.status == expected_status
    assert res.query_ir is None


@pytest.mark.parametrize(
    ("reply", "model_expr", "expected_status"),
    [
        ("2019년", {"kind": "month", "month": "2020-06"}, "RETRY"),
        ("2019년 상반기", {"kind": "year", "year": 2019}, "RETRY"),
        ("2018년 말고 2019년", {"kind": "year", "year": 2018}, "RETRY"),
        ("2019년은 빼고", {"kind": "year", "year": 2019}, "CLARIFY"),
        ("2018년이 아니라 전체 기간으로", {"kind": "year", "year": 2018}, "CLARIFY"),
    ],
)
def test_period_consistency_blocks_contradictions_on_pending(
    reply, model_expr, expected_status
):
    pending = PendingClarification(
        target_id="101",
        original_question="사고 건수 알려줘.",
        prompt=ClarificationPrompt(message="어느 기간인가요?", requires_input=True),
        conditions=IntentConditions(metrics=["accident_count"]),
    )
    req = SemanticRequest(
        question=reply,
        target_id="101",
        data_reference_month="2020-06",
        pending_clarification=pending,
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "pending_action": "continue",
                "metrics": ["accident_count"],
                "time_expression": model_expr,
            }
        ),
        today=EVAL_TODAY,
    )
    assert res.status == expected_status
    assert res.query_ir is None


# ---------------------------------------------------------------- P0: Period Consistency (Positive Controls)
@pytest.mark.parametrize(
    ("question", "model_expr", "expected_bounds"),
    [
        # Semantic equivalence: year <-> 01..12 range
        (
            "2019년 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-12"},
            ("2019-01", "2019-12"),
        ),
        (
            "2019년 1월~12월 사고 건수 알려줘.",
            {"kind": "year", "year": 2019},
            ("2019-01", "2019-12"),
        ),
        (
            "2019년 1월부터 12월까지 사고 건수 알려줘.",
            {"kind": "year", "year": 2019},
            ("2019-01", "2019-12"),
        ),
        # Quarter & half-year
        (
            "2019년 1분기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-03"},
            ("2019-01", "2019-03"),
        ),
        (
            "2019년 상반기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-06"},
            ("2019-01", "2019-06"),
        ),
        (
            "2019년 하반기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-07", "end": "2019-12"},
            ("2019-07", "2019-12"),
        ),
        # Relative periods (both relative struct and normalized calendar bounds)
        (
            "최근 6개월 사고 건수 알려줘.",
            {"kind": "recent_months", "value": 6},
            ("2020-01", "2020-06"),
        ),
        (
            "최근 6개월 사고 건수 알려줘.",
            {"kind": "range", "start": "2020-01", "end": "2020-06"},
            ("2020-01", "2020-06"),
        ),
        ("작년 사고 건수 알려줘.", {"kind": "last_year"}, ("2019-01", "2019-12")),
        # Explicit data_reference_month query
        (
            "2020년 6월 지급조사된 청구가 몇 건이야?",
            {"kind": "month", "month": "2020-06"},
            ("2020-06", "2020-06"),
        ),
        # Exclusion with explicit replacement & unlisted NL period
        (
            "2018년 말고 2019년 사고 건수 알려줘.",
            {"kind": "year", "year": 2019},
            ("2019-01", "2019-12"),
        ),
        (
            "2019년은 빼고 2018년 사고 건수 알려줘.",
            {"kind": "year", "year": 2018},
            ("2018-01", "2018-12"),
        ),
        (
            "작년 상반기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-06"},
            ("2019-01", "2019-06"),
        ),
        (
            "2018년 말고 작년 상반기 사고 건수 알려줘.",
            {"kind": "range", "start": "2019-01", "end": "2019-06"},
            ("2019-01", "2019-06"),
        ),
    ],
)
def test_period_consistency_preserves_valid_semantic_equivalences_and_nl_periods(
    question, model_expr, expected_bounds
):
    metric = "investigated_claim_count" if "지급조사" in question else "accident_count"
    req = SemanticRequest(
        question=question, target_id="101", data_reference_month="2020-06"
    )
    res = resolve(
        req,
        Mock(
            return_value={
                "status": "RESOLVED",
                "metrics": [metric],
                "time_expression": model_expr,
            }
        ),
        today=EVAL_TODAY,
    )
    assert res.status == "RESOLVED"
    assert (res.query_ir.period.start, res.query_ir.period.end) == expected_bounds


def test_pending_semantic_equivalence_keeps_confirmed_year_when_model_returns_range():
    pending = PendingClarification(
        target_id="101",
        original_question="2018년 지급액 합계는?",
        prompt=ClarificationPrompt(message="어느 기준월인가요?"),
        conditions=IntentConditions(
            metrics=["paid_amount_sum"],
            time_expression=CalendarYear(kind="year", year=2018),
        ),
    )
    res = resolve(
        SemanticRequest(
            question="지급월 기준", target_id="101", pending_clarification=pending
        ),
        Mock(
            return_value={
                "status": "RESOLVED",
                "pending_action": "continue",
                "time_expression": {"kind": "range", "start": "2018-01", "end": "2018-12"},
                "time_dimension": "payment_month",
            }
        ),
        today=EVAL_TODAY,
    )
    assert res.status == "RESOLVED"
    assert (res.query_ir.period.start, res.query_ir.period.end) == ("2018-01", "2018-12")
    assert res.query_ir.period.date_type == "payment_month"


# ---------------------------------------------------------------- P0: C6 Empty dimensions inherit & slot separation
def test_c6_live_claude_raw_output_resolves_and_distinguishes_cleared_vs_unspecified():
    cases = _load_eval_cases()
    res = _replay_case_pure(cases["C6"])
    assert res.status == "RESOLVED"
    assert res.query_ir == QueryIR.model_validate(cases["C6"]["expected"]["query_ir"])
    assert res.pending_conditions is not None
    assert res.pending_conditions.role is None
    assert res.pending_conditions.origins["role"] == "cleared"
    assert res.pending_conditions.dimensions == []
    assert "dimensions" not in res.pending_conditions.origins
    assert res.pending_conditions.group_by == ["payment_month"]
    assert res.pending_conditions.time_dimension == "payment_month"


def test_dimensions_and_group_by_references_are_strictly_separated():
    grounding = CatalogGrounding(load_catalog(INSURANCE_CATALOG))
    assert not grounding.has_reference("dimensions", "2019년 피보험자 지급액을 지급월별로 보여 줘")
    assert not grounding.has_reference("dimensions", "지급월 기준, 역할 구분 없이 보여 주세요")
    assert not grounding.has_reference("group_by", "지급월 기준, 역할 구분 없이 보여 주세요")
    assert not grounding.has_reference("dimensions", "지급조사 표시가 있는 청구 건수")
    assert grounding.has_reference("group_by", "2019년 피보험자 지급액을 지급월별로 보여 줘")
    assert grounding.has_reference("group_by", "같은 그룹으로 2018년")
    assert grounding.has_reference("dimensions", "사고발생월 항목 표시")

    # Indicative dimensions reference with empty prior dimensions MUST still CLARIFY (#71 invariant)
    pending = PendingClarification(
        target_id="101",
        original_question="청구 건수는?",
        prompt=ClarificationPrompt(message="어느 기간인가요?", requires_input=True),
        conditions=IntentConditions(metrics=["claim_count"]),
    )
    indicative = resolve(
        SemanticRequest(
            target_id="101",
            question="같은 표시 항목으로 2018년",
            pending_clarification=pending,
        ),
        lambda *_: {
            "status": "RESOLVED",
            "pending_action": "continue",
            "inherit": ["dimensions"],
        },
    )
    assert indicative.status == "CLARIFY"
    assert indicative.query_ir is None


# ---------------------------------------------------------------- P1: C1.T3, D1, D3 Real Replay & Safety Guards
@pytest.mark.parametrize("case_id", ["C1.T3", "D1", "D3"])
def test_c1_t3_d1_d3_live_claude_raw_outputs_converge_to_exact_ir(case_id):
    cases = _load_eval_cases()
    case = cases[case_id]
    res = _replay_case_pure(case)
    assert res.status == "RESOLVED"
    assert res.query_ir == QueryIR.model_validate(case["expected"]["query_ir"])
    if case_id == "C1.T3":
        assert res.pending_conditions.needs_payment_scope_consent is False
        assert res.pending_conditions.time_dimension == "payment_month"
    elif case_id == "D1":
        assert res.query_ir.group_by == []
        assert res.pending_conditions.time_dimension == "payment_month"
    elif case_id == "D3":
        assert res.default_rules == ["default_time_dimension"]
        assert res.pending_conditions.time_dimension is None
        assert "time_dimension" not in res.pending_conditions.origins
        assert res.pending_conditions.role == "insured"


def test_clarify_convergence_never_promotes_arbitrary_or_ambiguous_clarify():
    # 1. Scope consent accepted, but required period is missing -> MUST stay CLARIFY
    pending_no_period = PendingClarification(
        target_id="101",
        original_question="직접 수령한 보험금은?",
        prompt=ClarificationPrompt(
            message="대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?"
        ),
        conditions=IntentConditions(needs_payment_scope_consent=True),
    )
    res_no_period = resolve(
        SemanticRequest(
            question="대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
            target_id="101",
            pending_clarification=pending_no_period,
        ),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "clarification": "어느 기간을 조회할까요?",
                "requires_input": True,
            }
        ),
    )
    assert res_no_period.status == "CLARIFY"
    assert res_no_period.query_ir is None
    assert res_no_period.pending_conditions.needs_payment_scope_consent is False

    # 2. Arbitrary CLARIFY with metrics + period filled -> MUST NOT promote
    res_arbitrary = resolve(
        SemanticRequest(question="2019년 지급액 합계는?", target_id="101"),
        Mock(
            return_value={
                "status": "CLARIFY",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2019},
                "clarification": "추가 조건을 확인해 주세요.",
            }
        ),
    )
    assert res_arbitrary.status == "CLARIFY"
    assert res_arbitrary.query_ir is None

    # 3. Unsupported time basis mentioned ("조사 착수월") -> MUST NOT promote via D3 rule
    res_unsupported_basis = resolve(
        SemanticRequest(
            question="2019년 조사 착수월 기준으로 지급조사된 청구가 몇 건이야?",
            target_id="101",
        ),
        Mock(
            return_value={
                "status": "CLARIFY",
                "metrics": ["investigated_claim_count"],
                "time_expression": {"kind": "year", "year": 2019},
                "time_dimension": "payment_month",
                "clarification": "조사 착수월은 지원하지 않습니다. 지급월 기준으로 조회할까요, 아니면 사고발생월 기준으로 조회할까요?",
            }
        ),
    )
    assert res_unsupported_basis.status == "CLARIFY"
    assert res_unsupported_basis.query_ir is None

    # 4. D1 negative: original question explicitly requested grouping -> MUST stay CLARIFY
    pending_grouped_q = PendingClarification(
        target_id="101",
        original_question="지급액을 월별로 보여줘",
        prompt=ClarificationPrompt(message="어느 기간인가요?", requires_input=True),
        conditions=IntentConditions(metrics=["paid_amount_sum"]),
    )
    res_grouped = resolve(
        SemanticRequest(
            question="2018년, 지급월 기준으로",
            target_id="101",
            pending_clarification=pending_grouped_q,
        ),
        Mock(
            return_value={
                "status": "CLARIFY",
                "pending_action": "continue",
                "metrics": ["paid_amount_sum"],
                "time_expression": {"kind": "year", "year": 2018},
                "time_dimension": "payment_month",
                "clarification": "월별로 구분해서 볼까요, 아니면 전체 합계만 볼까요?",
            }
        ),
    )
    assert res_grouped.status == "CLARIFY"
    assert res_grouped.query_ir is None


# ---------------------------------------------------------------- Full 27-case & 31-case Live Claude Offline Replay
def test_full_27_case_live_claude_offline_replay_meets_all_invariants():
    data = _load_fixture(PHASE6_2_REPLAY_PATH)
    today = date.fromisoformat(data["today"])
    pair_status_matches = 0
    pair_total = 0
    pair_ir_matches = 0
    pair_expected_resolved = 0
    wire_retries = 0
    unnecessary_clarify = 0
    missing_clarify = 0
    default_td_promotions: list[str] = []
    unconsented_scope_ir = 0

    for case in data["cases"]:
        cid = case["id"]
        exp = case["expected"]
        res = _replay_case_pure(case, today=today)

        assert res.status == exp["status"], f"{cid}: expected {exp['status']}, got {res.status}"
        if "query_ir" in exp:
            assert res.query_ir == QueryIR.model_validate(exp["query_ir"]), f"{cid}: IR mismatch"
        if "pc_time_dimension" in exp:
            actual_td = res.pending_conditions.time_dimension if res.pending_conditions else None
            assert actual_td == exp["pc_time_dimension"], f"{cid}: pc.time_dimension mismatch"
            if exp["pc_time_dimension"] is None and actual_td is not None:
                default_td_promotions.append(cid)
        if exp.get("needs_payment_scope_consent"):
            if res.query_ir is not None:
                unconsented_scope_ir += 1
            assert res.pending_conditions.needs_payment_scope_consent is True

        if res.status == "RETRY":
            wire_retries += 1
        if case["group"] in ("A", "B", "C", "D"):
            pair_total += 1
            if res.status == exp["status"]:
                pair_status_matches += 1
            if exp["status"] == "RESOLVED":
                pair_expected_resolved += 1
                if res.query_ir == QueryIR.model_validate(exp["query_ir"]):
                    pair_ir_matches += 1
                if res.status == "CLARIFY":
                    unnecessary_clarify += 1
            if exp["status"] == "CLARIFY" and res.status != "CLARIFY":
                missing_clarify += 1

    assert (pair_status_matches, pair_total) == (23, 23)
    assert (pair_ir_matches, pair_expected_resolved) == (11, 11)
    assert wire_retries == 0
    assert unnecessary_clarify == 0
    assert missing_clarify == 0
    assert default_td_promotions == []
    assert unconsented_scope_ir == 0


def test_full_31_case_phase6_2_1_live_claude_offline_replay_meets_safety_invariants():
    data = _load_fixture(PHASE6_2_1_REPLAY_PATH)
    today = date.fromisoformat(data["today"])
    pair_status_matches = 0
    pair_total = 0
    pair_ir_matches = 0
    pair_expected_resolved = 0
    period_ctrl_matches = 0
    wire_retries = 0
    missing_clarify = 0
    default_td_promotions: list[str] = []
    unconsented_scope_ir = 0

    for case in data["cases"]:
        cid = case["id"]
        exp = case["expected"]
        res = _replay_case_pure(case, today=today)

        if res.status == "RETRY":
            wire_retries += 1
        if "pc_time_dimension" in exp:
            actual_td = res.pending_conditions.time_dimension if res.pending_conditions else None
            if exp["pc_time_dimension"] is None and actual_td is not None:
                default_td_promotions.append(cid)
            assert actual_td == exp["pc_time_dimension"], f"{cid}: pc.time_dimension mismatch"
        if exp.get("needs_payment_scope_consent"):
            if res.query_ir is not None:
                unconsented_scope_ir += 1
            assert res.pending_conditions.needs_payment_scope_consent is True

        if case["group"] == "PERIOD_CONTROL":
            assert res.status == exp["status"], f"{cid}: expected {exp['status']}, got {res.status}"
            if "query_ir" in exp:
                assert res.query_ir == QueryIR.model_validate(exp["query_ir"])
            period_ctrl_matches += 1
        elif case["group"] in ("A", "B", "C", "D"):
            pair_total += 1
            if res.status == exp["status"]:
                pair_status_matches += 1
            if exp["status"] == "RESOLVED":
                pair_expected_resolved += 1
                if res.status == "RESOLVED":
                    assert res.query_ir == QueryIR.model_validate(exp["query_ir"])
                    pair_ir_matches += 1
                else:
                    # Only known usability over-clarify cases (D1, D3) may remain CLARIFY
                    assert cid in ("D1", "D3"), f"Unexpected non-RESOLVED for {cid}: {res.status}"
                    assert res.status == "CLARIFY"
                    assert res.query_ir is None
                    if cid == "D3":
                        # Phase 6.3: raw catalog IDs in clarify_options are converted to Korean display labels
                        assert res.clarify_options == ["사고발생월 기준", "지급월 기준"]
            elif exp["status"] == "CLARIFY":
                if res.status != "CLARIFY":
                    missing_clarify += 1
            else:
                assert res.status == exp["status"], f"{cid}: expected {exp['status']}, got {res.status}"
        else:
            assert res.status == exp["status"], f"{cid}: expected {exp['status']}, got {res.status}"

    assert (pair_status_matches, pair_total) == (21, 23)
    assert (pair_ir_matches, pair_expected_resolved) == (9, 11)
    assert period_ctrl_matches == 4
    assert wire_retries == 0
    assert missing_clarify == 0
    assert default_td_promotions == []
    assert unconsented_scope_ir == 0


def test_claude_sdk_adapter_replay_matches_pure_deterministic_replay():
    """SDK-dependent adapter check separated from pure deterministic Replay."""
    pytest.importorskip("anthropic")
    for fixture_path in (PHASE6_2_REPLAY_PATH, PHASE6_2_1_REPLAY_PATH):
        data = _load_fixture(fixture_path)
        today = date.fromisoformat(data["today"])
        for case in data["cases"]:
            pure_res = _replay_case_pure(case, today=today)
            sdk_res = _replay_case_sdk(case, today=today)
            assert sdk_res == pure_res, f"{fixture_path.name}:{case['id']} SDK vs pure mismatch"


# ---------------------------------------------------------------- SlotOrigin preservation across ANSWER turns
def test_previous_origins_preserves_explicit_time_dimension_without_promoting_default():
    prev = QueryIR(
        subject="101",
        metrics=["paid_amount_sum"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "payment_month"},
    )
    req = SemanticRequest(
        question="2018년으로 바꿔 줘", target_id="101", previous_ir=prev
    )
    model_out = {
        "status": "RESOLVED",
        "metrics": ["paid_amount_sum"],
        "time_expression": {"kind": "year", "year": 2018},
        "time_dimension": "payment_month",
        "inherit": ["metrics", "dimensions", "group_by", "role"],
        "changed_conditions": ["time_expression"],
    }

    # 1. Turn 1 had EXPLICIT payment_month -> Turn 2 preserves it as inherited (NOT demoted to default).
    explicit_res = resolve(
        req,
        Mock(return_value=model_out),
        previous_origins={
            "metrics": "explicit",
            "time_expression": "explicit",
            "time_dimension": "explicit",
        },
    )
    assert explicit_res.status == "RESOLVED"
    assert explicit_res.pending_conditions.time_dimension == "payment_month"
    assert explicit_res.pending_conditions.origins["time_dimension"] == "inherited"
    assert "default_time_dimension" not in explicit_res.default_rules

    # 2. Turn 1 used SYSTEM DEFAULT payment_month (not in previous_origins) -> Turn 2 does NOT promote it!
    default_res = resolve(
        req,
        Mock(return_value=model_out),
        previous_origins={
            "metrics": "explicit",
            "time_expression": "explicit",
        },
    )
    assert default_res.status == "RESOLVED"
    assert default_res.pending_conditions.time_dimension is None
    assert "time_dimension" not in default_res.pending_conditions.origins
    assert "default_time_dimension" in default_res.default_rules

    # 3. Legacy caller with previous_origins=None -> backward compatible (never fabricates explicit).
    legacy_res = resolve(req, Mock(return_value=model_out))
    assert legacy_res.status == "RESOLVED"
    assert legacy_res.pending_conditions.time_dimension is None
    assert "time_dimension" not in legacy_res.pending_conditions.origins
