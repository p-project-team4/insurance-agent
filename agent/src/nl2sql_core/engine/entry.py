"""엔진 입구: run(ir, scope) -> EngineResult.

순서: 컴파일 -> 실행 전 검사 -> 데이터 기간 확인 -> 실행 -> 상태 판정.
엔진은 스스로 다시 시도하지 않고 상태와 사유 코드만 돌려준다 (D10).
DB 접속 실패·시간 초과 같은 환경 오류만 EngineError 로 던진다.
성공은 EXECUTED 이고 ANSWER 는 backend 가 결과 검증 뒤에 붙인다.
실행 전 검사 실패는 RETRY (재해석 신호). total·total_column 은 비워 둔다.
"""

from __future__ import annotations

import time
from collections.abc import Sequence

from nl2sql_core.contracts import EmptyReason, EngineResult, EngineStatus, QueryIR, Scope
from nl2sql_core.engine.catalog import ACCD, METRICS, PMNT, PMNTDTL
from nl2sql_core.engine.compiler import CompiledQuery, compile_ir
from nl2sql_core.engine.errors import (
    ABSTAIN_OUT_OF_RANGE,
    ENGINE_TIMEOUT,
    RETRY_PRECHECK_FAILED,
    CompileError,
    EngineError,
    ExecutionTimeout,
)
from nl2sql_core.engine.executor import RANGE_COLUMNS, Executor, PostgresExecutor
from nl2sql_core.engine.precheck import precheck

PARTIAL_RANGE_RULE = "요청 기간 중 데이터가 있는 구간만 집계"
EMPTY_RULE = "조건에 맞는 행이 없어 0으로 표시"
EMPTY_NULL_RULE = "조건에 맞는 행이 없어 합계를 비워 둠"

_default: Executor | None = None


def _default_executor() -> Executor:
    global _default
    if _default is None:
        _default = PostgresExecutor()
    return _default


def _fmt_ym(ym6: str) -> str:
    return f"{ym6[:4]}-{ym6[4:]}"


def range_source_for_query(
    metrics: Sequence[str] | None, date_type: str | None
) -> tuple[str, str] | None:
    """지표·기간 기준에 해당하는 권위 있는 (테이블, 컬럼). 모르면 None."""
    if date_type == "accident_month":
        return ACCD, "accd_dt"
    if date_type == "payment_month":
        tables = {METRICS[m].table for m in (metrics or ()) if m in METRICS}
        for t in (PMNTDTL, PMNT):
            if t in tables:
                return t, "pmnt_dt"
    return None


def data_ranges(
    executor: Executor | None = None,
) -> dict[tuple[str, str], tuple[str, str] | None]:
    """실제 DB의 허용 기간 컬럼별 (시작월, 종료월)을 한 스냅샷에서 조회한다 (캐시 안 함)."""
    ex = executor or _default_executor()
    out: dict[tuple[str, str], tuple[str, str] | None] = {}
    try:
        with ex.session() as sess:
            for src in sorted(RANGE_COLUMNS):
                span = sess.data_range(*src)
                out[src] = (_fmt_ym(span[0]), _fmt_ym(span[1])) if span is not None else None
    except ExecutionTimeout:
        raise EngineError(ENGINE_TIMEOUT, "조회 시간이 제한을 넘었습니다.") from None
    return out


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


def _result(status: EngineStatus, reason: str | None, message: str | None, **kw) -> EngineResult:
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
            EngineStatus.RETRY,
            RETRY_PRECHECK_FAILED,
            "실행 전 검사를 통과하지 못해 조회하지 않았습니다.",
            validation=validation,
            applied_rules=rules,
            **base,
        )

    ex = executor or _default_executor()

    assert ir.period is not None  # 컴파일러가 CLARIFY 로 막았다
    src = _range_source(ir, q)
    # 기간 확인 → 판정 → 본 조회를 한 트랜잭션(같은 스냅샷)에서 한다. 빠져나오면 롤백된다.
    try:
        with ex.session() as sess:
            if src is not None:
                span = sess.data_range(*src)
                req = (ir.period.start.replace("-", ""), ir.period.end.replace("-", ""))
                if span is None or req[1] < span[0] or req[0] > span[1]:
                    if span is not None:
                        span_s, span_e = _fmt_ym(span[0]), _fmt_ym(span[1])
                        base["scope"]["데이터 제공 범위"] = f"{span_s}~{span_e}"
                        req_label = (
                            f"{ir.period.start.replace('-', '.')}~{ir.period.end.replace('-', '.')}"
                        )
                        avail_label = f"{span_s.replace('-', '.')}~{span_e.replace('-', '.')}"
                        out_msg = (
                            f"요청한 기간({req_label})은 조회 가능한 데이터 기간"
                            f"({avail_label}) 밖입니다. "
                            "'사고 없음'이 아니라 '해당 기간 데이터 없음'입니다."
                        )
                    else:
                        out_msg = "요청한 기간에 해당하는 데이터가 없어 답을 확정할 수 없습니다."
                    return _result(
                        EngineStatus.ABSTAIN,
                        ABSTAIN_OUT_OF_RANGE,
                        out_msg,
                        empty_reason=EmptyReason.NO_DATA_IN_RANGE,
                        validation=validation,
                        applied_rules=rules,
                        **base,
                    )
                if req[0] < span[0] or req[1] > span[1]:
                    rules.append(PARTIAL_RANGE_RULE)
                    span_s, span_e = _fmt_ym(span[0]), _fmt_ym(span[1])
                    eff_raw = (max(req[0], span[0]), min(req[1], span[1]))
                    eff_s, eff_e = _fmt_ym(eff_raw[0]), _fmt_ym(eff_raw[1])
                    base["scope"]["데이터 제공 범위"] = f"{span_s}~{span_e}"
                    base["scope"]["실제 반영 기간"] = f"{eff_s}~{eff_e}"

            t0 = time.perf_counter()
            out = sess.execute(q.sql, q.params)
            elapsed = (time.perf_counter() - t0) * 1000
    except ExecutionTimeout:
        raise EngineError(ENGINE_TIMEOUT, "조회 시간이 제한을 넘었습니다.") from None

    rows = [list(r) for r in out.rows]
    empty: EmptyReason | None = None
    if not rows:
        # 판단은 "DB 가 0줄을 줬는가" 하나뿐이다. 값이 0 이거나 NULL 이어도 행이 있으면 그대로 둔다.
        empty = EmptyReason.NO_MATCH
        if not ir.group_by and not ir.dimensions:
            # 칸마다 지표 정의의 empty_value 로 채운다 (건수는 0, 지급액 합계는 None)
            cols = list(out.columns) or list(q.columns)
            vals = [METRICS[c].empty_value for c in cols]
            rows = [vals]
            if any(v is not None for v in vals):
                rules.append(EMPTY_RULE)
            if any(v is None for v in vals):
                rules.append(EMPTY_NULL_RULE)

    return _result(
        EngineStatus.EXECUTED,
        None,
        None,
        columns=list(out.columns) or list(q.columns),
        rows=rows,
        row_count=len(rows),
        truncated=out.truncated,
        empty_reason=empty,
        validation=validation,
        applied_rules=rules,
        elapsed_ms=elapsed,
        **base,
    )
