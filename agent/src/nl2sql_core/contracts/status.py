"""처리 상태와 결과 0건의 원인."""

from __future__ import annotations

from enum import StrEnum


class Status(StrEnum):
    """처리 상태.

    RETRY는 엔진 내부 전용이다 (컴파일 실패 등으로 질의 해석을 다시 시도하라는 신호).
    사용자에게 나가는 응답에는 ANSWER, CLARIFY, BLOCK, ABSTAIN만 쓴다.
    """

    ANSWER = "ANSWER"
    CLARIFY = "CLARIFY"
    BLOCK = "BLOCK"
    ABSTAIN = "ABSTAIN"
    RETRY = "RETRY"


class EmptyReason(StrEnum):
    """결과 0건의 원인. backend/src/query_service/contracts.py 와 같은 이름·값."""

    NO_DATA_IN_RANGE = "NO_DATA_IN_RANGE"
    NO_MATCH = "NO_MATCH"
