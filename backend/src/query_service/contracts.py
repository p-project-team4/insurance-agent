"""POST /query 요청·응답 형식 (프론트엔드 frontend/README.md 제안안과 frontend/client.py 기준).

이 파일이 API 계약의 기준이다. 필드를 바꾸면 frontend/client.py의 normalize()와
backend/README.md의 예시도 같이 고친다.

공동 상태·사유 코드(Status, ReasonCode, EmptyReason)는 backend인 이 파일에 둔다.
nl2sql_core.contracts 쪽 정의는 이 파일과 같은 이름·값으로 맞춘다.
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


class ReasonCode(StrEnum):
    """응답 사유 코드 (`상태_이유`). docs/status-criteria.md 의 사유 코드 표와 같다.

    공동 상태·사유 코드는 backend에 두기로 했다. 다른 모듈은 이 값을 기준으로 맞춘다.
    """

    BLOCK_PII = "BLOCK_PII"
    BLOCK_PERSON_TARGETING = "BLOCK_PERSON_TARGETING"
    BLOCK_CREDIT_INFO = "BLOCK_CREDIT_INFO"
    BLOCK_WRITE_REQUEST = "BLOCK_WRITE_REQUEST"
    BLOCK_PROMPT_INJECTION = "BLOCK_PROMPT_INJECTION"
    BLOCK_SQL_FRAGMENT = "BLOCK_SQL_FRAGMENT"
    ABSTAIN_JUDGMENT = "ABSTAIN_JUDGMENT"
    ABSTAIN_UNSUPPORTED_ITEM = "ABSTAIN_UNSUPPORTED_ITEM"
    ABSTAIN_CROSS_PERSON = "ABSTAIN_CROSS_PERSON"
    ABSTAIN_OUT_OF_RANGE = "ABSTAIN_OUT_OF_RANGE"
    CLARIFY_UNDEFINED_ROLE = "CLARIFY_UNDEFINED_ROLE"
    CLARIFY_SAME_ACCIDENT = "CLARIFY_SAME_ACCIDENT"
    CLARIFY_NO_BASELINE = "CLARIFY_NO_BASELINE"
    # 검증 단계용 (status-criteria.md 제안 코드)
    CLARIFY_AMBIGUOUS_IR = "CLARIFY_AMBIGUOUS_IR"  # Judge: IR이 질문과 다르게 해석될 수 있음
    ABSTAIN_JUDGE_FAILED = "ABSTAIN_JUDGE_FAILED"  # Judge 재시도 한도 초과
    ABSTAIN_PRECHECK_FAILED = "ABSTAIN_PRECHECK_FAILED"  # 실행 전 검사 실패, 재시도 한도 초과
    ABSTAIN_RESULT_INVALID = "ABSTAIN_RESULT_INVALID"  # 결과 검증 실패, 재시도 한도 초과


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
