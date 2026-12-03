"""엔진 반환 형식."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from nl2sql_core.contracts.status import EmptyReason, Status


class EngineResult(BaseModel):
    """엔진 결과 초안, 백엔드와 합의 전.

    backend/src/query_service/ports.py의 EngineResult 필드(answer, columns, rows, sql, query_ir,
    applied_rules, scope, validation, empty_reason)를 모두 포함하고, 상태와 실행 정보를 더했다.
    answer는 엔진이 비워 둔다 (문장 만들기는 다른 모듈 몫).
    """

    model_config = ConfigDict(extra="forbid")

    status: Status
    reason_code: str | None = None
    message: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    empty_reason: EmptyReason | None = None
    sql: str | None = None
    params: list[Any] = Field(default_factory=list)
    query_ir: dict[str, Any] | None = None
    applied_rules: list[str] = Field(default_factory=list)
    scope: dict[str, str] = Field(default_factory=dict)
    validation: list[dict[str, str]] = Field(default_factory=list)
    elapsed_ms: float | None = None
    answer: str = ""
