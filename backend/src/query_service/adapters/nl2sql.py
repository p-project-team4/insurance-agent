"""nl2sql_core 엔진 어댑터 (골격): QueryEngine.run(ir, scope) → compile_ir → 실행기 → EngineResult.

- Query IR: backend는 semantic_layer.models.QueryIR을 쓰고, nl2sql_core.contracts.QueryIR(사본)로
  다시 검증해 넘긴다. 필드가 같아야 한다 (다르면 pydantic 오류 = 예외 → API ERROR).
- Scope: insurance_common.Scope → nl2sql_core.contracts.Scope (같은 필드 allowed_join_sns).
- CompileError(status, reason_code, message) → EngineResult(status=RETRY/BLOCK/CLARIFY ...).
  RETRY는 그래프 retry 노드가 interpret로 돌려 재해석한다.
- 실행 성공은 EngineStatus.EXECUTED. ANSWER는 validate_result 통과 후 backend가 붙인다.

nl2sql_core는 backend의 필수 의존성이 아니다 (pip install -e ../agent 를 해야 쓸 수 있다).
그래서 import를 run() 안에서 한다.

TODO(실행기): nl2sql_core에 실행기가 생기면 Executor 자리에 넣는다.
  읽기 전용 역할 접속, statement_timeout, 행 수 상한(넘으면 truncated=True),
  실행 시간(elapsed_ms) 기록. 실행 오류는 예외로 올린다 (상태로 바꾸지 않는다).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any

from query_service.contracts import EmptyReason
from query_service.ports import EngineResult, EngineStatus, QueryIR, Scope

# (sql, params) → 행 목록. 컬럼 순서는 CompiledQuery.columns 와 같아야 한다.
Executor = Callable[[str, Sequence[Any]], list[list[Any]]]


class Nl2SqlEngineAdapter:
    """QueryEngine 구현 (골격). executor가 없으면 컴파일까지만 하고 실행 단계에서 예외를 낸다."""

    def __init__(self, executor: Executor | None = None) -> None:
        self.executor = executor

    def run(self, ir: QueryIR, scope: Scope) -> EngineResult:
        from nl2sql_core.contracts import QueryIR as EngineIR
        from nl2sql_core.contracts import Scope as EngineScope
        from nl2sql_core.engine import CompileError, compile_ir

        ir_dump = ir.model_dump(mode="json")
        engine_ir = EngineIR.model_validate(ir_dump)
        engine_scope = EngineScope(allowed_join_sns=scope.allowed_join_sns)
        try:
            compiled = compile_ir(engine_ir, engine_scope)
        except CompileError as e:
            # nl2sql_core.Status(RETRY/BLOCK/CLARIFY) → 공용 EngineStatus (같은 문자열 값)
            return EngineResult(
                status=EngineStatus(e.status.value),
                reason_code=e.reason_code,
                message=e.message,
                query_ir=ir_dump,
            )

        if self.executor is None:
            raise NotImplementedError("nl2sql_core 실행기가 아직 연결되지 않았습니다 (TODO).")
        started = time.perf_counter()
        rows = [list(row) for row in self.executor(compiled.sql, compiled.params)]
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        return EngineResult(
            status=EngineStatus.EXECUTED,
            columns=list(compiled.columns),
            rows=rows,
            empty_reason=None if rows else EmptyReason.NO_MATCH,
            sql=compiled.sql,
            params=list(compiled.params),
            query_ir=ir_dump,
            applied_rules=list(compiled.applied_rules),
            scope={"허용 대상 수": str(len(scope.allowed_join_sns))},
            elapsed_ms=elapsed,
        )
