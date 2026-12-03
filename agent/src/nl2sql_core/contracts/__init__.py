"""공동 계약: Query IR, 상태 코드, 실행기 반환 형식 (모두 초안, 팀 합의 전)."""

from nl2sql_core.contracts.ir import Period, QueryIR
from nl2sql_core.contracts.result import EngineResult
from nl2sql_core.contracts.scope import Scope
from nl2sql_core.contracts.status import EmptyReason, Status

__all__ = ["EmptyReason", "EngineResult", "Period", "QueryIR", "Scope", "Status"]
