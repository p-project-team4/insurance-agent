"""POST /query 요청·응답 형식 (프론트엔드 frontend/README.md 제안안과 frontend/client.py 기준).

이 파일이 API 계약의 기준이다. 필드를 바꾸면 frontend/client.py의 normalize()와
backend/README.md의 예시도 같이 고친다.

공동 상태·사유 코드(Status, ReasonCode, EmptyReason)는 공용 패키지 insurance_common에 있다.
이 파일은 하위 호환을 위해 다시 내보낸다 (기존 `from query_service.contracts import Status` 유지).
"""

from __future__ import annotations

from typing import Any

from insurance_common.contracts import EmptyReason, InternalStatus, ReasonCode, Status
from pydantic import BaseModel, Field, field_validator

__all__ = [
    "EmptyReason",
    "Evidence",
    "InternalStatus",
    "QueryRequest",
    "QueryResponse",
    "ReasonCode",
    "Status",
    "Table",
    "ValidationItem",
]

# 요청 대상자 ID 형식은 프론트엔드(mock_data.TARGET_PATTERN)와 같다.
TARGET_PATTERN = r"^[A-Za-z0-9가-힣_-]{1,20}$"
SESSION_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
QUESTION_MAX_LEN = 500


class QueryRequest(BaseModel):
    session_id: str = Field(pattern=SESSION_PATTERN, description="대화 맥락을 잇는 ID")
    question: str = Field(min_length=1, max_length=QUESTION_MAX_LEN)
    target: str | None = Field(default=None, pattern=TARGET_PATTERN, description="요청 대상자")

    @field_validator("question")
    @classmethod
    def _strip_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("질문이 비어 있습니다.")
        return value


class Table(BaseModel):
    columns: list[str]
    rows: list[list[Any]]


class ValidationItem(BaseModel):
    check: str
    result: str


class SemanticEvidence(BaseModel):
    """해석기가 보고한 규칙, Python이 실행한 규칙과 적용된 기간 기준."""

    semantic_rules: list[str] = Field(default_factory=list)
    default_rules: list[str] = Field(default_factory=list)
    constraint_rules: list[str] = Field(default_factory=list)
    time_basis: str | None = None


class Evidence(BaseModel):
    semantic: SemanticEvidence | None = None
    applied_rules: list[str] = Field(default_factory=list)
    scope: dict[str, str] = Field(default_factory=dict)
    row_count: int | None = None
    # True면 행 수 상한에서 잘린 결과다. 이때 row_count는 표시한 행 수이지 전체 건수가 아니다.
    truncated: bool = False
    empty_reason: EmptyReason | None = None
    validation: list[ValidationItem] = Field(default_factory=list)
    sql: str | None = None
    query_ir: dict[str, Any] | None = None


class QueryResponse(BaseModel):
    status: Status
    answer: str = ""
    message: str | None = None
    clarify_options: list[str] = Field(default_factory=list)
    table: Table | None = None
    evidence: Evidence = Field(default_factory=Evidence)
    # 프론트엔드 제안안에 없는 추가 필드. client.normalize()는 모르는 필드를 무시하므로 안전하다.
    request_id: str | None = Field(default=None, description="로그 추적용 요청 ID")
    reason_code: str | None = Field(default=None, description="BLOCK/ABSTAIN/CLARIFY 사유 코드")
