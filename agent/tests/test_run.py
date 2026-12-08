"""엔진 입구 run 단위 테스트. 가짜 실행기를 끼워 DB 없이 상태 판정 규칙 1~7을 확인한다."""

from __future__ import annotations

from contextlib import contextmanager

import insurance_common
import pytest

from nl2sql_core.contracts import EmptyReason, EngineStatus, Period, QueryIR, Scope
from nl2sql_core.engine import EngineError, QueryOutput, run
from nl2sql_core.engine import entry as run_module
from nl2sql_core.engine.catalog import ACCD
from nl2sql_core.engine.compiler import CompiledQuery
from nl2sql_core.engine.errors import ExecutionTimeout

SCOPE = Scope(allowed_join_sns=frozenset({9000101}))


class FakeExecutor:
    def __init__(self, output=None, span=("201807", "202006"), error=None, range_error=None):
        self.output = output or QueryOutput(["claim_count"], [(3,)])
        self.span = span
        self.error = error
        self.range_error = range_error
        self.executed = 0
        self.sessions = 0
        self.open_sessions = 0

    @contextmanager
    def session(self):
        self.sessions += 1
        self.open_sessions += 1
        try:
            yield self
        finally:
            self.open_sessions -= 1

    def execute(self, sql, params):
        self.executed += 1
        if self.error:
            raise self.error
        return self.output

    def data_range(self, table, column):
        if self.range_error:
            raise self.range_error
        return self.span


def ir(**kw) -> QueryIR:
    kw.setdefault("subject", "9000101")
    kw.setdefault("role", "insured")
    kw.setdefault("metrics", ["claim_count"])
    kw.setdefault("period", Period(start="2019-01", end="2019-12", date_type="accident_month"))
    return QueryIR(**kw)


def test_1_compile_error_becomes_result():
    r = run(ir(subject="1"), SCOPE, executor=FakeExecutor())
    assert (r.status, r.reason_code) == (EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION")
    assert r.message and "1" not in r.message
    r = run(ir(period=None), SCOPE, executor=FakeExecutor())
    assert (r.status, r.reason_code) == (EngineStatus.CLARIFY, "CLARIFY_NO_DATE_TYPE")
    r = run(ir(metrics=["nope"]), SCOPE, executor=FakeExecutor())
    assert (r.status, r.reason_code) == (EngineStatus.RETRY, "RETRY_COMPILE_FAILED")


def test_2_precheck_failure_retries_without_executing(monkeypatch):
    bad = [{"check": "x", "result": "실패"}]
    monkeypatch.setattr(run_module, "precheck", lambda q, s: (False, bad))
    ex = FakeExecutor()
    r = run(ir(), SCOPE, executor=ex)
    assert (r.status, r.reason_code) == (EngineStatus.RETRY, "RETRY_PRECHECK_FAILED")
    assert r.validation == bad and ex.executed == 0


def test_3_out_of_range_abstains_without_executing():
    ex = FakeExecutor(span=("202101", "202112"))
    r = run(ir(), SCOPE, executor=ex)
    assert (r.status, r.reason_code) == (EngineStatus.ABSTAIN, "ABSTAIN_OUT_OF_RANGE")
    assert r.empty_reason == EmptyReason.NO_DATA_IN_RANGE
    assert ex.executed == 0 and r.rows == []


def test_3_partial_overlap_runs_and_adds_rule():
    r = run(ir(), SCOPE, executor=FakeExecutor(span=("201906", "202006")))
    assert r.status == EngineStatus.EXECUTED
    assert "요청 기간 중 데이터가 있는 구간만 집계" in r.applied_rules
    full = run(ir(), SCOPE, executor=FakeExecutor())
    assert "요청 기간 중 데이터가 있는 구간만 집계" not in full.applied_rules


def test_3_no_data_at_all_abstains():
    r = run(ir(), SCOPE, executor=FakeExecutor(span=None))
    assert r.reason_code == "ABSTAIN_OUT_OF_RANGE"


def test_4_timeout_raises_engine_error():
    with pytest.raises(EngineError) as e:
        run(ir(), SCOPE, executor=FakeExecutor(error=ExecutionTimeout("x")))
    assert e.value.reason_code == "ENGINE_TIMEOUT"
    assert "x" not in e.value.message


def test_4_range_timeout_raises_engine_error():
    ex = FakeExecutor(range_error=ExecutionTimeout("secret-sql"))
    with pytest.raises(EngineError) as e:
        run(ir(), SCOPE, executor=ex)
    assert e.value.reason_code == "ENGINE_TIMEOUT"
    assert "secret-sql" not in e.value.message
    assert ex.executed == 0
    assert ex.open_sessions == 0


def test_range_check_and_query_share_one_session():
    ex = FakeExecutor()
    run(ir(), SCOPE, executor=ex)
    assert ex.sessions == 1 and ex.executed == 1 and ex.open_sessions == 0


def test_out_of_range_closes_session_without_query():
    ex = FakeExecutor(span=("202101", "202112"))
    run(ir(), SCOPE, executor=ex)
    assert ex.sessions == 1 and ex.executed == 0 and ex.open_sessions == 0


def test_5_zero_rows_is_no_match_answer():
    ex = FakeExecutor(QueryOutput(["accident_month", "claim_count"], []))
    r = run(ir(group_by=["accident_month"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.row_count == 0 and r.rows == []


def test_5a_aggregate_zero_rows_is_zero_with_no_match():
    r = run(ir(), SCOPE, executor=FakeExecutor(QueryOutput(["claim_count"], [])))
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [[0]] and r.row_count == 1
    assert "조건에 맞는 행이 없어 0으로 표시" in r.applied_rules


@pytest.mark.parametrize("metric", ["paid_count", "denied_count"])
def test_5a1_review_count_zero_rows_is_zero_with_no_match(metric):
    # 지급·부지급 건수는 건수라 조건에 맞는 행이 없으면 0 (합계처럼 비우지 않는다)
    ex = FakeExecutor(QueryOutput([metric], []))
    r = run(ir(metrics=[metric]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [[0]] and r.row_count == 1
    assert "조건에 맞는 행이 없어 0으로 표시" in r.applied_rules
    assert "조건에 맞는 행이 없어 합계를 비워 둠" not in r.applied_rules


def test_5a2_paid_sum_zero_rows_is_none_with_no_match():
    ex = FakeExecutor(QueryOutput(["paid_amount_sum"], []))
    r = run(ir(metrics=["paid_amount_sum"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [[None]] and r.row_count == 1
    assert "조건에 맞는 행이 없어 합계를 비워 둠" in r.applied_rules
    assert "조건에 맞는 행이 없어 0으로 표시" not in r.applied_rules


def test_5a3_count_and_paid_sum_zero_rows_mixed(monkeypatch):
    # 지금 컴파일러는 기준 테이블이 다른 지표를 막으므로, 컴파일 결과를 직접 만들어 넣는다
    cols = ["claim_count", "paid_amount_sum"]
    q = CompiledQuery("SELECT 1", (), cols, [], frozenset({ACCD}))
    monkeypatch.setattr(run_module, "compile_ir", lambda ir_, scope: q)
    monkeypatch.setattr(run_module, "precheck", lambda q_, s: (True, []))
    ex = FakeExecutor(QueryOutput(cols, []))
    r = run(ir(metrics=cols), SCOPE, executor=ex)
    assert r.empty_reason == EmptyReason.NO_MATCH and r.rows == [[0, None]]
    assert "조건에 맞는 행이 없어 0으로 표시" in r.applied_rules
    assert "조건에 맞는 행이 없어 합계를 비워 둠" in r.applied_rules


def test_5b_row_with_zero_sum_stays_zero():
    r = run(ir(), SCOPE, executor=FakeExecutor(QueryOutput(["claim_count"], [(0,)])))
    assert r.status == EngineStatus.EXECUTED and r.empty_reason is None
    assert r.rows == [[0]]
    assert "조건에 맞는 행이 없어 0으로 표시" not in r.applied_rules


def test_5c_row_with_null_sum_stays_null():
    ex = FakeExecutor(QueryOutput(["paid_amount_sum"], [(None,)]))
    r = run(ir(metrics=["paid_amount_sum"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason is None
    assert r.rows == [[None]]
    assert "조건에 맞는 행이 없어 0으로 표시" not in r.applied_rules


def test_5d_grouped_zero_rows_stays_empty_list():
    ex = FakeExecutor(QueryOutput(["accident_month", "claim_count"], []))
    r = run(ir(group_by=["accident_month"]), SCOPE, executor=ex)
    assert r.empty_reason == EmptyReason.NO_MATCH and r.rows == [] and r.row_count == 0
    assert "조건에 맞는 행이 없어 0으로 표시" not in r.applied_rules


def test_5e_grouped_paid_sum_zero_rows_stays_empty_list():
    ex = FakeExecutor(QueryOutput(["accident_month", "paid_amount_sum"], []))
    r = run(ir(metrics=["paid_amount_sum"], group_by=["accident_month"]), SCOPE, executor=ex)
    assert r.empty_reason == EmptyReason.NO_MATCH and r.rows == [] and r.row_count == 0
    assert "조건에 맞는 행이 없어 합계를 비워 둠" not in r.applied_rules


def test_5_nonzero_aggregate_is_not_empty():
    r = run(ir(), SCOPE, executor=FakeExecutor())
    assert r.empty_reason is None and r.rows == [[3]]


def test_6_truncated_passed_through():
    ex = FakeExecutor(QueryOutput(["accident_month", "claim_count"], [("201901", 1)], True))
    r = run(ir(group_by=["accident_month"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.truncated and r.row_count == 1


def test_7_engine_error_propagates():
    err = EngineError("ENGINE_DB_UNAVAILABLE", "DB에 접속하지 못했습니다.")
    with pytest.raises(EngineError) as e:
        run(ir(), SCOPE, executor=FakeExecutor(error=err))
    assert e.value.reason_code == "ENGINE_DB_UNAVAILABLE"


def test_result_is_shared_engine_result_and_executed():
    r = run(ir(), SCOPE, executor=FakeExecutor())
    assert isinstance(r, insurance_common.EngineResult)
    assert r.status is insurance_common.EngineStatus.EXECUTED
    assert r.row_count == 1 and r.total is None and r.total_column is None


def test_normal_answer_fields_and_determinism():
    r1 = run(ir(), SCOPE, executor=FakeExecutor())
    r2 = run(ir(), SCOPE, executor=FakeExecutor())
    assert r1.status == EngineStatus.EXECUTED
    assert r1.columns == ["claim_count"] and r1.rows == [[3]] and r1.row_count == 1
    assert r1.sql and isinstance(r1.params, list) and r1.query_ir == ir().model_dump()
    assert r1.scope == {"대상": "9000101"} and r1.answer == ""
    assert len(r1.validation) == 4 and r1.applied_rules
    assert r1.elapsed_ms is not None
    assert r1.model_dump(exclude={"elapsed_ms"}) == r2.model_dump(exclude={"elapsed_ms"})
