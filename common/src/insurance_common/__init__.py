"""insurance_common: 모듈 사이 공동 계약 (상태 코드, 사유 코드, 엔진 입출력 형식)."""

from insurance_common.contracts import (
    RESPONSE_STATUSES,
    EmptyReason,
    EngineResult,
    EngineStatus,
    InternalStatus,
    ReasonCode,
    Scope,
    Status,
)

__all__ = [
    "RESPONSE_STATUSES",
    "EmptyReason",
    "EngineResult",
    "EngineStatus",
    "InternalStatus",
    "ReasonCode",
    "Scope",
    "Status",
]
__version__ = "0.1.0"
