"""공동 계약. 상태·결과·권한 범위는 공용 패키지(insurance_common)에서 그대로 가져온다.

Query IR(ir.py)만 이 패키지에 사본이 있다 (공용 패키지에 없음, 합의 전).
"""

from insurance_common import (
    EmptyReason,
    EngineResult,
    EngineStatus,
    ReasonCode,
    Scope,
    Status,
)

from nl2sql_core.contracts.ir import Period, QueryIR

__all__ = [
    "EmptyReason",
    "EngineResult",
    "EngineStatus",
    "Period",
    "QueryIR",
    "ReasonCode",
    "Scope",
    "Status",
]
