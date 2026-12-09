"""LangGraph State 정의와 로그 필드.

State는 두 부분으로 나뉜다.
- 대화 단위(세션 내내 유지): session_id, history, context_target, previous_ir, pending_clarification
- 턴 단위(질문마다 새로 시작): 나머지 전부. new_turn_state()로 매번 초기화한다.

체크포인터가 session_id(thread_id)별로 State를 저장하므로, 턴 단위 필드를 초기화하지 않으면
이전 질문의 값이 남는다. 그래서 그래프를 부를 때는 항상 new_turn_state()로 입력을 만든다.
"""

from __future__ import annotations

import operator
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict

PIPELINE_VERSION = "mock-0.3"

# 감사 로그(JSON 한 줄)에 남기는 필드.
# 응답 본문(answer, table)은 크기와 개인정보 문제로 남기지 않는다.
LOG_FIELDS = (
    "request_id",
    "session_id",
    "turn",
    "received_at",
    "pipeline_version",
    "question",
    "target",
    "status",
    "reason_code",
    "node_trace",
    "node_ms",
    "applied_rules",
    "query_ir",
    "judge",
    "sql",
    "row_count",
    "truncated",
    "empty_reason",
    "validation",
    "retry_count",
    "retry_reasons",
    "last_attempt",  # 재해석 한도 초과로 끝난 턴의 마지막 시도 (로그 전용, #47)
    "error",
    "latency_ms",
)


class Turn(TypedDict):
    """history에 쌓는 이전 턴 요약. 후속 질문 해석(맥락 잇기)에 쓴다."""

    question: str
    target: str | None
    status: str
    reason_code: str | None
    query_ir: dict[str, Any] | None


class GraphState(TypedDict, total=False):
    # ---- 대화 단위
    session_id: str
    history: Annotated[list[Turn], operator.add]  # 노드가 [turn]을 돌려주면 뒤에 붙는다
    # 마지막으로 답한(ANSWER) 턴의 Query IR과 슬롯 출처(SlotOrigin). 다음 턴 interpret에 넘긴다.
    # new_turn_state()가 건드리지 않으므로 체크포인터에 세션별로 남는다.
    previous_ir: dict[str, Any] | None
    previous_origins: dict[str, str] | None

    pending_clarification: dict[str, Any] | None
    context_target: str | None

    # ---- 턴 입력
    request_id: str
    turn: int
    received_at: str
    pipeline_version: str
    question: str
    target: str | None

    # ---- 판단 결과 (BLOCK/ABSTAIN/CLARIFY 노드가 채움)
    status: str | None
    reason_code: str | None
    message: str | None
    clarify_options: list[str]

    # ---- 해석 결과 (interpret 노드가 채움, query_ir는 아래 조회 결과와 같이 씀)
    requires_input: bool
    pending_conditions: dict[str, Any] | None
    pending_policy_stop: dict[str, Any] | None
    detected_clarification: dict[str, Any] | None
    fresh_question: bool
    db_data_ranges: dict[str, Any] | None
    semantic: dict[str, Any] | None
    interpret_rules: list[str]  # 해석 단계에서 적용한 규칙 (engine 규칙 앞에 붙인다)

    # ---- 조회 결과 (engine 노드가 채움)
    answer: str
    columns: list[str]
    rows: list[list[Any]]
    sql: str | None
    query_ir: dict[str, Any] | None
    row_count: int | None
    truncated: bool  # 엔진이 행 수 상한(QUERY_MAX_ROWS)에서 결과를 잘랐는지
    empty_reason: str | None
    applied_rules: list[str]
    scope: dict[str, str]
    validation: list[dict[str, str]]
    total: float | None  # 결과 검증용 전체 합계 (엔진이 줄 때만)
    total_column: str | None  # total과 대조할 세부 값 컬럼

    # ---- 재해석 (engine의 실행 전 검사 RETRY, validate_result 실패 시)
    attempted_ir: dict[str, Any] | None
    feedback: list[str]
    retry_count: int  # 지금까지 한 재해석 횟수 (처음 시도는 0)
    retry_reasons: list[str]  # 시도별 실패 사유 코드. 다음 시도의 엔진 feedback으로 넘긴다
    # 재해석 한도 초과로 끝난 턴의 마지막 시도 {stage, query_ir, sql}. 응답에는 쓰지 않고
    # 감사 로그에만 남긴다 (#47). 그 밖의 턴은 None.
    last_attempt: dict[str, Any] | None
    failure: dict[str, str] | None  # 이번 시도의 실패 {"stage", "code", "message"}

    # ---- LLM Judge (judge 노드가 켜져 있을 때만 채움, #26)
    # 시도마다 판정 {"query_ir", "action", "error_types"}를 쌓는다.
    # 평가 하네스(#28)에서 Judge 판정을 집계할 때 쓴다.
    judge: list[dict[str, Any]]

    # ---- 실행 기록 (로그용)
    node_trace: list[str]  # 지나간 노드 이름 순서 (턴마다 초기화)
    node_ms: dict[str, float]  # 노드별 소요 시간(ms)
    error: str | None
    latency_ms: float | None


def new_turn_state(session_id: str, question: str, target: str | None, turn: int) -> dict[str, Any]:
    """턴 단위 필드를 모두 기본값으로 채운 그래프 입력.

    history, previous_ir는 넣지 않는다 (체크포인트에 쌓인 값을 그대로 이어 쓴다).
    """
    return {
        "session_id": session_id,
        "fresh_question": False,
        "db_data_ranges": None,
        "detected_clarification": None,
        "pending_policy_stop": None,
        "request_id": uuid.uuid4().hex,
        "turn": turn,
        "received_at": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "pipeline_version": PIPELINE_VERSION,
        "question": question,
        "target": target,
        "status": None,
        "reason_code": None,
        "message": None,
        "clarify_options": [],
        **new_attempt_state(),
        "attempted_ir": None,
        "feedback": [],
        "retry_count": 0,
        "retry_reasons": [],
        "last_attempt": None,
        "failure": None,
        "judge": [],
        "node_trace": [],
        "node_ms": {},
        "error": None,
        "latency_ms": None,
    }


def new_attempt_state() -> dict[str, Any]:
    """한 번의 해석·실행 결과. 재해석 시작과 한도 종료 때 함께 비운다."""
    return {
        "pending_conditions": None,
        "requires_input": False,
        "semantic": None,
        "interpret_rules": [],
        "answer": "",
        "columns": [],
        "rows": [],
        "sql": None,
        "query_ir": None,
        "row_count": None,
        "truncated": False,
        "empty_reason": None,
        "applied_rules": [],
        "scope": {},
        "validation": [],
        "total": None,
        "total_column": None,
    }
