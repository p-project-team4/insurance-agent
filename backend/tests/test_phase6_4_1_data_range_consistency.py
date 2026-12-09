"""Phase 6.4.1 P0/P1 Backend + Engine tests: data range consistency matrix & S4-T3 E2E."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date

import pytest

pytest.importorskip("nl2sql_core.engine", reason="nl2sql_core 미설치")

from nl2sql_core.engine import EngineError, QueryOutput  # noqa: E402
from nl2sql_core.engine.catalog import ACCD, PMNT, PMNTDTL  # noqa: E402
from semantic_layer.claude import _ClaudeIntent  # noqa: E402
from semantic_layer.grounding import CatalogGrounding  # noqa: E402
from semantic_layer.models import SemanticRequest  # noqa: E402
from semantic_layer.service import INSURANCE_CATALOG, load_catalog  # noqa: E402

from query_service.adapters.nl2sql import Nl2SqlEngineAdapter  # noqa: E402
from query_service.adapters.semantic import SemanticLayerInterpreter  # noqa: E402
from query_service.contracts import QueryRequest, Status  # noqa: E402
from query_service.mocks import PARTIAL_RANGE_RULE, RuleScopeChecker, mock_components  # noqa: E402
from query_service.service import QueryService  # noqa: E402

TODAY = date(2026, 12, 9)
GROUNDING = CatalogGrounding(load_catalog(INSURANCE_CATALOG))


class MultiSourceFakeExecutor:
    """Fake Executor supporting per-(table, column) spans and dynamic range shifts."""

    def __init__(
        self,
        *,
        spans: dict[tuple[str, str], tuple[str, str] | None] | None = None,
        default_span: tuple[str, str] | None = ("201807", "202006"),
        rows: list[tuple] = ((4,),),
        columns: list[str] | None = None,
        range_error: Exception | None = None,
        exec_error: Exception | None = None,
    ) -> None:
        self.spans = dict(spans or {})
        self.default_span = default_span
        self.rows = [tuple(r) for r in rows]
        self.columns = columns
        self.range_error = range_error
        self.exec_error = exec_error
        self.executed_sql: list[tuple[str, list]] = []
        self.range_queries = 0

    @contextmanager
    def session(self):
        yield self

    def data_range(self, table: str, column: str):
        self.range_queries += 1
        if self.range_error is not None:
            raise self.range_error
        key = (table, column)
        if key in self.spans:
            return self.spans[key]
        return self.default_span

    def execute(self, sql: str, params):
        if self.exec_error is not None:
            raise self.exec_error
        self.executed_sql.append((sql, list(params)))
        cols = self.columns or self._infer_columns(sql)
        return QueryOutput(cols, self.rows, False)

    @staticmethod
    def _infer_columns(sql: str) -> list[str]:
        for name in (
            "paid_amount_sum",
            "accident_count",
            "investigated_claim_count",
            "claim_count",
        ):
            if f"AS {name}" in sql:
                return [name]
        return ["claim_count"]


def _scripted_interpreter(outputs: list[dict]):
    idx = {"i": 0}
    calls: list[dict] = []

    def _fn(_prompt: str, request_json: str):
        req = SemanticRequest.model_validate_json(request_json)
        calls.append(json.loads(request_json))
        raw = outputs[min(idx["i"], len(outputs) - 1)]
        idx["i"] += 1
        pending = req.pending_clarification
        return _ClaudeIntent.model_validate_json(
            json.dumps(raw, ensure_ascii=False), strict=True
        ).to_domain(
            pending.conditions if pending else None,
            previous=req.previous_ir,
            question=req.question,
            grounding=GROUNDING,
            data_start_month=req.data_start_month,
            data_reference_month=req.data_reference_month,
        )

    return _fn, calls


def _base_wire(**kw) -> dict:
    base = {
        "status": "RESOLVED",
        "metrics": ["accident_count"],
        "dimensions": [],
        "group_by": [],
        "role": "",
        "time_expression": {
            "kind": "year",
            "start": "",
            "end": "",
            "month": "",
            "year": 2019,
            "value": 0,
        },
        "time_dimension": "",
        "requires_input": False,
        "clarify_options": [],
        "changed_conditions": [],
        "pending_action": "",
        "inherit": [],
        "target_change": False,
        "clarification": "",
        "reason": "",
        "applied_rules": ["distinguish_accident_claim"],
    }
    base.update(kw)
    return base


def _make_service(
    ex: MultiSourceFakeExecutor,
    outputs: list[dict],
    *,
    backend_start: date = date(2018, 6, 1),
    backend_end: date = date(2020, 6, 30),
) -> tuple[QueryService, list[dict]]:
    interp_fn, calls = _scripted_interpreter(outputs)
    c = mock_components(data_start=backend_start, data_end=backend_end, today=lambda: TODAY)
    c.scope = RuleScopeChecker(data_start=backend_start, data_end=backend_end, today=lambda: TODAY)
    c.interpreter = SemanticLayerInterpreter(
        interp_fn,
        data_start_month=backend_start.strftime("%Y-%m"),
        data_reference_month=backend_end.strftime("%Y-%m"),
    )
    c.engine = Nl2SqlEngineAdapter(ex)
    return QueryService(c), calls


# ---------------------------------------------------------------- Mismatch Matrix
def test_7b_backend_narrower_than_db_does_not_preblock_or_fabricate_partial_evidence():
    """DEFECT-DB-02: Backend 2019-01..2019-12 vs real DB 2018-07..2020-06."""
    # 7B1: 2018-07..2018-12 exists in real DB -> must NOT be pre-blocked by stale Backend config
    ex1 = MultiSourceFakeExecutor(default_span=("201807", "202006"), rows=[(2,)])
    svc1, _ = _make_service(
        ex1,
        [
            _base_wire(
                time_expression={
                    "kind": "range",
                    "start": "2018-07",
                    "end": "2018-12",
                    "month": "",
                    "year": 0,
                    "value": 0,
                }
            )
        ],
        backend_start=date(2019, 1, 1),
        backend_end=date(2019, 12, 31),
    )
    r1 = svc1.ask(
        QueryRequest(session_id="7b1", question="2018년 7월부터 12월 사고 건수", target="9000701")
    )
    assert r1.status is Status.ANSWER
    assert r1.table is not None and r1.table.rows == [[2]]
    assert r1.message is None
    assert "데이터 제공 범위" not in r1.evidence.scope
    assert "실제 반영 기간" not in r1.evidence.scope
    assert PARTIAL_RANGE_RULE not in r1.evidence.applied_rules

    # 7B2: 2018-07..2019-12 fully within real DB -> must NOT stamp stale 2019-01~2019-12
    ex2 = MultiSourceFakeExecutor(default_span=("201807", "202006"), rows=[(4,)])
    svc2, _ = _make_service(
        ex2,
        [
            _base_wire(
                time_expression={
                    "kind": "range",
                    "start": "2018-07",
                    "end": "2019-12",
                    "month": "",
                    "year": 0,
                    "value": 0,
                }
            )
        ],
        backend_start=date(2019, 1, 1),
        backend_end=date(2019, 12, 31),
    )
    r2 = svc2.ask(
        QueryRequest(
            session_id="7b2", question="2018년 7월부터 2019년 12월 사고 건수", target="9000701"
        )
    )
    assert r2.status is Status.ANSWER
    assert r2.table is not None and r2.table.rows == [[4]]
    assert r2.message is None
    assert "2019-01~2019-12" not in str(r2.evidence.scope)
    assert "부분 집계" not in r2.answer
    assert "2018년 7월~2019년 12월" in r2.answer
    assert PARTIAL_RANGE_RULE not in r2.evidence.applied_rules


def test_7a_natural_drift_backend_wider_than_db_is_consistent_everywhere():
    """DEFECT-DB-03 / DEFECT-UI-02: Backend 2018-06..2020-06 vs real DB 2018-07..2020-06."""
    # 1. Request 2018-06 (outside real DB) -> ABSTAIN_OUT_OF_RANGE citing 2018.07~2020.06, SQL 0
    ex_out = MultiSourceFakeExecutor(default_span=("201807", "202006"), rows=[(0,)])
    svc_out, _ = _make_service(
        ex_out,
        [
            _base_wire(
                time_expression={
                    "kind": "month",
                    "start": "",
                    "end": "",
                    "month": "2018-06",
                    "year": 0,
                    "value": 0,
                }
            )
        ],
        backend_start=date(2018, 6, 1),
        backend_end=date(2020, 6, 30),
    )
    r_out = svc_out.ask(
        QueryRequest(session_id="7a-out", question="2018년 6월 사고 건수", target="9000701")
    )
    assert r_out.status is Status.ABSTAIN
    assert r_out.reason_code == "ABSTAIN_OUT_OF_RANGE"
    assert r_out.message and "2018.07~2020.06" in r_out.message
    assert "2018.06" not in r_out.message.split("밖")[0].split("데이터 기간")[-1]
    assert ex_out.executed_sql == []

    # 2. Request 2018 (partial overlap): message/answer/scope/rules all agree on 2018-07~2018-12
    ex_part = MultiSourceFakeExecutor(default_span=("201807", "202006"), rows=[(2,)])
    svc_part, _ = _make_service(
        ex_part,
        [
            _base_wire(
                time_expression={
                    "kind": "year",
                    "start": "",
                    "end": "",
                    "month": "",
                    "year": 2018,
                    "value": 0,
                }
            )
        ],
        backend_start=date(2018, 6, 1),
        backend_end=date(2020, 6, 30),
    )
    r_part = svc_part.ask(
        QueryRequest(session_id="7a-part", question="2018년 사고 건수", target="9000701")
    )
    assert r_part.status is Status.ANSWER
    assert r_part.evidence.scope == {
        "대상": "9000701",
        "데이터 제공 범위": "2018-07~2020-06",
        "실제 반영 기간": "2018-07~2018-12",
    }
    assert r_part.message is not None
    assert "2018.01~2018.12" in r_part.message
    assert "2018.07~2018.12" in r_part.message
    assert "2018.07~2020.06" in r_part.message
    assert "2018.06" not in r_part.message
    assert "2018년 7월~2018년 12월" in r_part.answer
    assert "2018년 7월~2020년 6월" in r_part.answer
    assert "2018년 6월" not in r_part.answer
    assert PARTIAL_RANGE_RULE in r_part.evidence.applied_rules
    assert (
        "데이터 제공 범위: 2018.07~2020.06 (실제 반영 구간: 2018.07~2018.12)"
        in r_part.evidence.applied_rules
    )

    # 3. Request 전체 기간 (all_available): resolves to DB 2018-07..2020-06, no partial warning
    ex_all = MultiSourceFakeExecutor(default_span=("201807", "202006"), rows=[(5,)])
    svc_all, _ = _make_service(
        ex_all,
        [
            _base_wire(
                time_expression={
                    "kind": "all_available",
                    "start": "2018-07",
                    "end": "",
                    "month": "",
                    "year": 0,
                    "value": 0,
                }
            )
        ],
        backend_start=date(2018, 6, 1),
        backend_end=date(2020, 6, 30),
    )
    r_all = svc_all.ask(
        QueryRequest(session_id="7a-all", question="전체 기간 사고 건수 알려줘", target="9000701")
    )
    assert r_all.status is Status.ANSWER
    assert r_all.evidence.query_ir is not None
    assert r_all.evidence.query_ir["period"] == {
        "start": "2018-07",
        "end": "2020-06",
        "date_type": "accident_month",
    }
    assert r_all.evidence.semantic is not None
    assert r_all.evidence.semantic.time_basis == "available_range=2018-07..2020-06"
    assert r_all.message is None
    assert "부분 집계" not in r_all.answer
    assert PARTIAL_RANGE_RULE not in r_all.evidence.applied_rules


def test_different_ranges_per_metric_and_time_basis():
    """accd_dt vs pmntdtl.pmnt_dt vs pmnt.pmnt_dt distinct available ranges."""
    spans = {
        (ACCD, "accd_dt"): ("201807", "202006"),
        (PMNTDTL, "pmnt_dt"): ("201901", "202005"),
        (PMNT, "pmnt_dt"): ("201810", "202004"),
    }

    # 1. 2018-08 paid_amount_sum by payment_month -> outside pmntdtl (2019-01..2020-05), SQL 0
    ex1 = MultiSourceFakeExecutor(spans=spans, rows=[(100,)])
    svc1, _ = _make_service(
        ex1,
        [
            _base_wire(
                metrics=["paid_amount_sum"],
                time_dimension="payment_month",
                time_expression={
                    "kind": "month",
                    "start": "",
                    "end": "",
                    "month": "2018-08",
                    "year": 0,
                    "value": 0,
                },
                applied_rules=["payment_attribution_scope"],
            )
        ],
    )
    r1 = svc1.ask(
        QueryRequest(session_id="m1", question="2018년 8월 지급액 합계", target="9000701")
    )
    assert r1.status is Status.ABSTAIN
    assert r1.reason_code == "ABSTAIN_OUT_OF_RANGE"
    assert r1.message and "2019.01~2020.05" in r1.message
    assert r1.evidence.scope == {"데이터 제공 범위": "2019-01~2020-05"}
    assert ex1.executed_sql == []

    # 2. 2018-08 paid_amount_sum by accident_month -> within accd_dt (2018-07..2020-06), ANSWER
    ex2 = MultiSourceFakeExecutor(spans=spans, rows=[(200,)])
    svc2, _ = _make_service(
        ex2,
        [
            _base_wire(
                metrics=["paid_amount_sum"],
                time_dimension="accident_month",
                time_expression={
                    "kind": "month",
                    "start": "",
                    "end": "",
                    "month": "2018-08",
                    "year": 0,
                    "value": 0,
                },
                applied_rules=["payment_attribution_scope"],
            )
        ],
    )
    r2 = svc2.ask(
        QueryRequest(
            session_id="m2", question="2018년 8월 사고발생월 기준 지급액 합계", target="9000701"
        )
    )
    assert r2.status is Status.ANSWER
    assert r2.table is not None and r2.table.rows == [[200]]
    assert r2.message is None

    # 3. 전체 기간 paid_amount_sum (payment_month) -> pmntdtl 2019-01..2020-05, within
    ex3 = MultiSourceFakeExecutor(spans=spans, rows=[(900,)])
    svc3, _ = _make_service(
        ex3,
        [
            _base_wire(
                metrics=["paid_amount_sum"],
                time_dimension="",
                time_expression={
                    "kind": "all_available",
                    "start": "",
                    "end": "",
                    "month": "",
                    "year": 0,
                    "value": 0,
                },
                applied_rules=["payment_attribution_scope"],
            )
        ],
    )
    r3 = svc3.ask(QueryRequest(session_id="m3", question="전체 기간 지급액 합계", target="9000701"))
    assert r3.status is Status.ANSWER
    assert r3.evidence.query_ir is not None
    assert r3.evidence.query_ir["period"] == {
        "start": "2019-01",
        "end": "2020-05",
        "date_type": "payment_month",
    }
    assert r3.message is None
    assert PARTIAL_RANGE_RULE not in r3.evidence.applied_rules


def test_db_unavailable_never_guesses_range_and_preserves_guard_and_rule_abstain():
    ex = MultiSourceFakeExecutor(
        range_error=EngineError("ENGINE_DB_UNAVAILABLE", "DB에 접속하지 못했습니다.")
    )
    svc, interp_calls = _make_service(ex, [_base_wire()])

    # Guard (BLOCK_PII) and non-period Scope rule (ABSTAIN_UNSUPPORTED_ITEM) need 0 DB calls
    r_pii = svc.ask(QueryRequest(session_id="u1", question="연루자 이름 알려줘", target="9000701"))
    assert r_pii.status is Status.BLOCK and r_pii.reason_code == "BLOCK_PII"
    r_unsup = svc.ask(QueryRequest(session_id="u2", question="면책 여부 알려줘", target="9000701"))
    assert r_unsup.status is Status.ABSTAIN and r_unsup.reason_code == "ABSTAIN_UNSUPPORTED_ITEM"
    assert ex.range_queries == 0

    # Data period query when DB is down -> raises EngineError (NEVER falls back to stale config!)
    with pytest.raises(EngineError) as exc:
        svc.ask(QueryRequest(session_id="u3", question="전체 기간 사고 건수", target="9000701"))
    assert exc.value.reason_code == "ENGINE_DB_UNAVAILABLE"
    assert interp_calls == []


def test_engine_execution_snapshot_overrides_mid_turn_db_shift():
    """DB range shifts between pre-engine lookup and engine.run(): Engine snapshot wins."""

    class ShiftingExecutor(MultiSourceFakeExecutor):
        def data_range(self, table: str, column: str):
            self.range_queries += 1
            # First 3 queries (pre-engine get_data_ranges) return narrow 2019-01..2019-12;
            # Engine execution snapshot query returns expanded 2018-07..2020-06!
            if self.range_queries <= 3:
                return ("201901", "201912")
            return ("201807", "202006")

    shifter = ShiftingExecutor(rows=[(4,)])
    svc, _ = _make_service(
        shifter,
        [
            _base_wire(
                time_expression={
                    "kind": "range",
                    "start": "2018-07",
                    "end": "2019-12",
                    "month": "",
                    "year": 0,
                    "value": 0,
                }
            )
        ],
        backend_start=date(2019, 1, 1),
        backend_end=date(2019, 12, 31),
    )
    r = svc.ask(
        QueryRequest(
            session_id="shift1", question="2018년 7월부터 2019년 12월 사고 건수", target="9000701"
        )
    )
    assert r.status is Status.ANSWER
    assert r.table is not None and r.table.rows == [[4]]
    assert r.message is None
    assert r.evidence.scope == {"대상": "9000701"}
    assert PARTIAL_RANGE_RULE not in r.evidence.applied_rules


def test_s4_consent_e2e_zero_engine_calls_before_consent_then_executes():
    raw_s4_t1 = _base_wire(
        status="CLARIFY",
        metrics=["paid_amount_sum"],
        time_expression={"kind": "", "start": "", "end": "", "month": "", "year": 0, "value": 0},
        requires_input=True,
        clarify_options=["관련 청구 전체에 기록된 지급액 합계", "기간을 지정하여 조회"],
        clarification=(
            "직접 수령한 보험금을 대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요? "
            "그리고 조회 기간을 선택해 주세요."
        ),
        applied_rules=["payment_attribution_scope"],
    )
    raw_s4_t2 = _base_wire(
        status="CLARIFY",
        metrics=["paid_amount_sum"],
        time_dimension="payment_month",
        requires_input=True,
        clarify_options=["관련 청구 전체에 기록된 지급액 합계로 조회"],
        pending_action="continue",
        clarification=(
            "2019년 지급월 기준으로 조회하시려면 지급액에 대해 최종 확인이 필요합니다. "
            "대상자 관련 청구 전체에 기록된 지급액 합계로 조회하시는 것이 맞습니까?"
        ),
        applied_rules=["payment_attribution_scope", "preserve_explicit_user_intent"],
    )
    raw_s4_t3 = _base_wire(
        status="RESOLVED",
        metrics=["paid_amount_sum"],
        time_dimension="payment_month",
        pending_action="continue",
        applied_rules=["payment_attribution_scope"],
    )

    ex = MultiSourceFakeExecutor(default_span=("201807", "202006"), rows=[(1000,)])
    svc, _ = _make_service(ex, [raw_s4_t1, raw_s4_t2, raw_s4_t3])

    r1 = svc.ask(
        QueryRequest(session_id="s4", question="직접 수령한 보험금은 얼마야?", target="9000101")
    )
    assert r1.status is Status.CLARIFY
    assert ex.executed_sql == []

    r2 = svc.ask(QueryRequest(session_id="s4", question="2019년, 지급월 기준", target="9000101"))
    assert r2.status is Status.CLARIFY
    assert ex.executed_sql == []

    r3 = svc.ask(
        QueryRequest(
            session_id="s4",
            question="네, 대상자 관련 청구 전체에 기록된 지급액 합계로 조회해 주세요",
            target="9000101",
        )
    )
    assert r3.status is Status.ANSWER
    assert len(ex.executed_sql) == 1
    assert r3.table is not None and r3.table.rows == [[1000]]
    assert r3.evidence.query_ir is not None
    assert r3.evidence.query_ir["metrics"] == ["paid_amount_sum"]
    assert r3.evidence.query_ir["period"] == {
        "start": "2019-01",
        "end": "2019-12",
        "date_type": "payment_month",
    }
