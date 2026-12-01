"""POST /query 요청·응답 형식 (프론트엔드 frontend/README.md 제안안과 frontend/client.py 기준).

이 파일이 API 계약의 기준이다. 필드를 바꾸면 frontend/client.py의 normalize()와
backend/README.md의 예시도 같이 고친다.

상태 코드 4가지(ANSWER/CLARIFY/BLOCK/ABSTAIN)는 nl2sql_core.contracts에 공동 계약이 생기면
그쪽 정의를 가져다 쓰도록 바꾼다 (지금은 비어 있어서 여기서 정의한다).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

# 요청 대상자 ID 형식은 프론트엔드(mock_data.TARGET_PATTERN)와 같다.
TARGET_PATTERN = r"^[A-Za-z0-9가-힣_-]{1,20}$"
SESSION_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
QUESTION_MAX_LEN = 500


class Status(StrEnum):
    """처리 상태. 평가셋의 '기대 처리'와 같은 이름을 쓴다."""

    ANSWER = "ANSWER"  # 조회해서 답함
    CLARIFY = "CLARIFY"  # 기준이 모호해 되물음 (clarify_options 제공)
    BLOCK = "BLOCK"  # 허용되지 않는 요청이라 실행 전 차단 (표 없음)
    ABSTAIN = "ABSTAIN"  # 데이터·범위 밖이라 답을 보류 (확인된 사실만 요약 가능)
    ERROR = "ERROR"  # 서버 내부 오류 (HTTP 500 응답에서만 사용)


class EmptyReason(StrEnum):
    """결과 0건의 원인. '데이터 범위 밖'과 '조건에 맞는 데이터 없음'을 구분한다."""

    NO_DATA_IN_RANGE = "NO_DATA_IN_RANGE"
    NO_MATCH = "NO_MATCH"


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


class Evidence(BaseModel):
    applied_rules: list[str] = Field(default_factory=list)
    scope: dict[str, str] = Field(default_factory=dict)
    row_count: int | None = None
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
