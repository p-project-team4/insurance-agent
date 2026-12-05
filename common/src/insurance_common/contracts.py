"""모듈 사이 공동 계약: 상태 코드, 사유 코드, 결과 0건 원인, 엔진 입출력 형식.

backend(query_service), agent(nl2sql_core), semantic_layer가 이 파일 하나를 기준으로 맞춘다.
값을 바꾸면 docs/status-criteria.md 와 frontend/client.py(응답 상태)도 같이 확인한다.

상태는 두 종류다.

- Status (응답용): 사용자에게 나가는 상태. ANSWER/CLARIFY/BLOCK/ABSTAIN,
  그리고 서버 오류 전용 ERROR.
- InternalStatus (내부용): 그래프 안에서만 쓰는 신호. 응답에는 절대 나가지 않는다.
    RESOLVED  시맨틱 레이어가 질문 해석을 끝냄 (Query IR 있음)
    RETRY     다시 해석하라는 신호 (해석 오류, 엔진 실행 전 검사 실패, 결과 검증 실패)
    EXECUTED  엔진이 SQL 실행까지 성공함. ANSWER는 backend가 결과 검증 통과 후에만 붙인다.

상태 변환표 (어느 단계의 어떤 상태가 그래프에서 어디로 가는가)

| 단계      | 받은 상태                 | 그래프 처리                           | 응답 상태        |
|-----------|---------------------------|---------------------------------------|------------------|
| 시맨틱    | RESOLVED                  | 진행 (query_ir를 들고 engine으로)     | -                |
| 시맨틱    | CLARIFY / BLOCK / ABSTAIN | 그대로 respond                        | 같은 값          |
| 시맨틱    | RETRY                     | retry → interpret 재해석 (최대 2회)   | 초과 시 ABSTAIN  |
| 엔진      | EXECUTED                  | validate_result에서 결과 검증         | 통과 시 ANSWER   |
| 엔진      | RETRY                     | retry → interpret 재해석 (최대 2회)   | 초과 시 ABSTAIN  |
| 엔진      | CLARIFY / BLOCK / ABSTAIN | 그대로 respond                        | 같은 값          |
| 결과 검증 | 실패                      | retry → interpret 재해석 (최대 2회)   | 초과 시 ABSTAIN  |
| 어디서든  | 예외 (ERROR)              | 상태가 아니라 예외. API가 HTTP 500 변환 | ERROR          |

ERROR는 엔진·시맨틱 레이어가 돌려주는 상태가 아니다.
실패는 예외로 올리고 API(api.py)만 ERROR를 쓴다.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Status(StrEnum):
    """응답 상태. 평가셋의 '기대 처리'와 같은 이름을 쓴다."""

    ANSWER = "ANSWER"  # 조회해서 답함 (결과 검증 통과 후에만)
    CLARIFY = "CLARIFY"  # 기준이 모호해 되물음 (clarify_options 제공)
    BLOCK = "BLOCK"  # 허용되지 않는 요청이라 실행 전 차단 (표 없음)
    ABSTAIN = "ABSTAIN"  # 데이터·범위 밖이라 답을 보류 (확인된 사실만 요약 가능)
    ERROR = "ERROR"  # 서버 내부 오류. HTTP 500 응답에서만 쓴다 (모듈이 돌려주는 상태 아님)


class InternalStatus(StrEnum):
    """그래프 내부 신호. 사용자 응답(QueryResponse.status)에는 절대 나가지 않는다."""

    RESOLVED = "RESOLVED"  # 해석 완료 (시맨틱 레이어 → Query IR)
    RETRY = "RETRY"  # 재해석 신호 (실행 전 검사·결과 검증 실패)
    EXECUTED = "EXECUTED"  # 엔진 실행 성공. 결과 검증 전이라 아직 ANSWER가 아니다


class EngineStatus(StrEnum):
    """엔진(QueryEngine.run)이 돌려주는 상태. 값은 InternalStatus·Status와 같은 문자열이다.

    ANSWER와 ERROR는 없다. 성공은 EXECUTED이고, 오류는 예외로 올린다.
    """

    EXECUTED = InternalStatus.EXECUTED.value  # 실행 성공 → 결과 검증
    RETRY = InternalStatus.RETRY.value  # 컴파일·실행 전 검사 실패 → 재해석
    CLARIFY = Status.CLARIFY.value  # 엔진이 되물어야 함 (예: 기간 기준 없음) → 그대로 응답
    BLOCK = Status.BLOCK.value  # 허용 범위 밖 조회 → 그대로 응답
    ABSTAIN = Status.ABSTAIN.value  # 답을 확정할 수 없음 → 그대로 응답


class ReasonCode(StrEnum):
    """사유 코드 (`상태_이유`). docs/status-criteria.md 의 사유 코드 표와 같다."""

    # ---- 판단 단계 (guard·scope·clarify)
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
    # ---- 해석 단계 (시맨틱 레이어). SemanticResult에 사유 코드가 없어 상태별 일반 코드를 쓴다.
    #      시맨틱 레이어가 사유 코드를 주게 되면 그 값으로 바꾼다.
    CLARIFY_NO_TARGET = "CLARIFY_NO_TARGET"  # 조사 대상(target)이 없음
    CLARIFY_SEMANTIC = "CLARIFY_SEMANTIC"
    BLOCK_SEMANTIC = "BLOCK_SEMANTIC"
    RETRY_SEMANTIC = "RETRY_SEMANTIC"  # 해석 오류. 응답에는 나가지 않는다.
    ABSTAIN_SEMANTIC = "ABSTAIN_SEMANTIC"
    # ---- 엔진 (nl2sql_core.engine.errors 와 같은 값)
    BLOCK_SCOPE_VIOLATION = "BLOCK_SCOPE_VIOLATION"  # 대상이 권한 범위 밖
    CLARIFY_NO_DATE_TYPE = "CLARIFY_NO_DATE_TYPE"  # 기간 기준 날짜를 알 수 없음
    RETRY_COMPILE_FAILED = "RETRY_COMPILE_FAILED"  # IR을 SQL로 못 바꿈 → 재해석
    # ---- 검증 단계 (status-criteria.md 제안 코드)
    CLARIFY_AMBIGUOUS_IR = "CLARIFY_AMBIGUOUS_IR"  # Judge: IR이 질문과 다르게 해석될 수 있음
    ABSTAIN_JUDGE_FAILED = "ABSTAIN_JUDGE_FAILED"  # Judge 재시도 한도 초과
    ABSTAIN_PRECHECK_FAILED = "ABSTAIN_PRECHECK_FAILED"  # 실행 전 검사 실패, 재시도 한도 초과
    ABSTAIN_RESULT_INVALID = "ABSTAIN_RESULT_INVALID"  # 결과 검증 실패, 재시도 한도 초과


class EmptyReason(StrEnum):
    """결과 0건의 원인. '데이터 범위 밖'과 '조건에 맞는 데이터 없음'을 구분한다."""

    NO_DATA_IN_RANGE = "NO_DATA_IN_RANGE"
    NO_MATCH = "NO_MATCH"


class Scope(BaseModel):
    """엔진 입력: 조회해도 되는 대상(가명 차주번호). nl2sql_core.contracts.Scope 와 같은 형식.

    MVP는 하나로 고정이지만 구조는 목록이다. 컴파일러가 WHERE 조건으로 강제한다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_join_sns: frozenset[int]

    @field_validator("allowed_join_sns")
    @classmethod
    def _not_empty(cls, value: frozenset[int]) -> frozenset[int]:
        if not value:
            raise ValueError("허용 대상이 비어 있으면 안 됩니다.")
        return value


class EngineResult(BaseModel):
    """엔진(QueryEngine.run) 반환 형식 확정안.

    - status: 성공은 EXECUTED. ANSWER는 backend가 결과 검증을 통과시킨 뒤에만 붙인다.
      RETRY는 그래프 안에서만 쓰이고 사용자 응답에는 나가지 않는다. 오류는 예외로 올린다.
    - status가 EXECUTED가 아니면 columns/rows/answer는 응답에 쓰지 않는다 (reason_code, message만).
    - total/total_column: 결과 검증용. total_column 값을 모두 더하면 total과 같아야 한다
      (둘 중 하나라도 없으면 합계 검사를 건너뛴다).
    - answer: 문장 만들기는 엔진 몫이 아니라서 비워 둬도 된다.
    """

    model_config = ConfigDict(extra="forbid")

    status: EngineStatus = EngineStatus.EXECUTED
    reason_code: str | None = None
    message: str | None = None

    answer: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int | None = None  # None이면 len(rows)로 본다
    truncated: bool = False  # 행 수 상한으로 잘렸는지
    empty_reason: EmptyReason | None = None

    sql: str | None = None
    params: list[Any] = Field(default_factory=list)
    query_ir: dict[str, Any] | None = None
    applied_rules: list[str] = Field(default_factory=list)
    scope: dict[str, str] = Field(default_factory=dict)  # 응답 근거에 보여줄 조회 범위 요약
    validation: list[dict[str, str]] = Field(default_factory=list)

    total: float | None = None
    total_column: str | None = None
    elapsed_ms: float | None = None

    @property
    def effective_row_count(self) -> int:
        return len(self.rows) if self.row_count is None else self.row_count


# 응답에 나갈 수 있는 상태 (ERROR는 API 오류 응답에서만)
RESPONSE_STATUSES = frozenset({Status.ANSWER, Status.CLARIFY, Status.BLOCK, Status.ABSTAIN})
