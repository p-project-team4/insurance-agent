"""컴파일 실패. 엔진 입구에서 status·reason_code 로 EngineResult 를 만든다."""

from __future__ import annotations

from nl2sql_core.contracts import Status

BLOCK_SCOPE_VIOLATION = "BLOCK_SCOPE_VIOLATION"
CLARIFY_NO_DATE_TYPE = "CLARIFY_NO_DATE_TYPE"
RETRY_COMPILE_FAILED = "RETRY_COMPILE_FAILED"


class CompileError(Exception):
    """메시지에 IR 값(대상 번호 등)을 넣지 않는다. 지표·차원 ID 이름은 괜찮다."""

    def __init__(self, status: Status, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.reason_code = reason_code
        self.message = message
