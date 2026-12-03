"""엔진 입구: run(ir, scope) -> EngineResult.

순서: 컴파일 -> 실행 전 검사 -> 데이터 기간 확인 -> 실행 -> 상태 판정.
엔진은 스스로 다시 시도하지 않고 상태와 사유 코드만 돌려준다 (D10).
DB 접속 실패 같은 환경 오류만 EngineError 로 던진다.
"""

from __future__ import annotations

import time

from nl2sql_core.contracts import EmptyReason, EngineResult, QueryIR, Scope, Status
from nl2sql_core.engine.catalog import ACCD, PMNT, PMNTDTL
from nl2sql_core.engine.compiler import CompiledQuery, compile_ir
from nl2sql_core.engine.errors import (
    ABSTAIN_OUT_OF_RANGE,
    ABSTAIN_PRECHECK_FAILED,
    RETRY_TIMEOUT,
    CompileError,
    ExecutionTimeout,
)
from nl2sql_core.engine.executor import Executor, PostgresExecutor
from nl2sql_core.engine.precheck import precheck

PARTIAL_RANGE_RULE = "요청 기간 중 데이터가 있는 구간만 집계"
EMPTY_RULE = "조건에 맞는 행이 없어 0으로 표시"

_default: Executor | None = None


def _default_executor() -> Executor:
    global _default
    if _default is None:
        _default = PostgresExecutor()
    return _default


def _range_source(ir: QueryIR, q: CompiledQuery) -> tuple[str, str] | None:
    """기간 기준에 해당하는 (테이블, 컬럼). 모르면 None (확인을 건너뛴다)."""
    assert ir.period is not None
    if ir.period.date_type == "accident_month":
        return ACCD, "accd_dt"
    if ir.period.date_type == "payment_month":
        for t in (PMNTDTL, PMNT):
            if t in q.tables:
                return t, "pmnt_dt"
    return None


def _result(status: Status, reason: str | None, message: str | None, **kw) -> EngineResult:
    return EngineResult(status=status, reason_code=reason, message=message, **kw)


def run(ir: QueryIR, scope: Scope, *, executor: Executor | None = None) -> EngineResult:
    try:
        q = compile_ir(ir, scope)
    except CompileError as e:
        return _result(e.status, e.reason_code, e.message)

    base = {
        "sql": q.sql,
        "params": list(q.params),
        "query_ir": ir.model_dump(),
        "scope": {"대상": ir.subject},
    }
    rules = list(q.applied_rules)

    ok, validation = precheck(q, scope)
    if not ok:
        return _result(
            Status.ABSTAIN,
            ABSTAIN_PRECHECK_FAILED,
            "실행 전 검사를 통과하지 못해 조회하지 않았습니다.",
            validation=validation,
            applied_rules=rules,
            **base,
        )

    ex = executor or _default_executor()

    assert ir.period is not None  # 컴파일러가 CLARIFY 로 막았다
    src = _range_source(ir, q)
    if src is not None:
        span = ex.data_range(*src)
        req = (ir.period.start.replace("-", ""), ir.period.end.replace("-", ""))
        if span is None or req[1] < span[0] or req[0] > span[1]:
            return _result(
                Status.ABSTAIN,
                ABSTAIN_OUT_OF_RANGE,
                "요청한 기간에 해당하는 데이터가 없어 답을 확정할 수 없습니다.",
                empty_reason=EmptyReason.NO_DATA_IN_RANGE,
                validation=validation,
                applied_rules=rules,
                **base,
            )
        if req[0] < span[0] or req[1] > span[1]:
            rules.append(PARTIAL_RANGE_RULE)

    t0 = time.perf_counter()
    try:
        out = ex.execute(q.sql, q.params)
    except ExecutionTimeout:
        return _result(
            Status.RETRY,
            RETRY_TIMEOUT,
            "조회 시간이 제한을 넘었습니다.",
            validation=validation,
            applied_rules=rules,
            **base,
        )
    elapsed = (time.perf_counter() - t0) * 1000

    rows = [list(r) for r in out.rows]
    empty: EmptyReason | None = None
    aggregate = not ir.group_by and not ir.dimensions
    if not rows:
        empty = EmptyReason.NO_MATCH
    elif aggregate and len(rows) == 1 and all(v in (0, None) for v in rows[0]):
        empty = EmptyReason.NO_MATCH
        rows = [[0 for _ in rows[0]]]
        rules.append(EMPTY_RULE)

    return _result(
        Status.ANSWER,
        None,
        None,
        columns=list(out.columns) or list(q.columns),
        rows=rows,
        row_count=len(rows) if rows else 0,
        truncated=out.truncated,
        empty_reason=empty,
        validation=validation,
        applied_rules=rules,
        elapsed_ms=elapsed,
        **base,
    )
