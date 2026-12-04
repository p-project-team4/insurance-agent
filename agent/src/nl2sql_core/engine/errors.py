"""컴파일 실패. 엔진 입구에서 status·reason_code 로 EngineResult 를 만든다."""

from __future__ import annotations

from nl2sql_core.contracts import EngineStatus

BLOCK_SCOPE_VIOLATION = "BLOCK_SCOPE_VIOLATION"
CLARIFY_NO_DATE_TYPE = "CLARIFY_NO_DATE_TYPE"
RETRY_COMPILE_FAILED = "RETRY_COMPILE_FAILED"


class CompileError(Exception):
    """메시지에 IR 값(대상 번호 등)을 넣지 않는다. 지표·차원 ID 이름은 괜찮다."""

    def __init__(self, status: EngineStatus, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.reason_code = reason_code
        self.message = message


# 엔진 입구(run)에서 정하는 사유 코드
# RETRY_PRECHECK_FAILED 는 공용 ReasonCode 에 아직 없다 (추가 요청 예정). 값이 같아야 한다.
RETRY_PRECHECK_FAILED = "RETRY_PRECHECK_FAILED"
ABSTAIN_OUT_OF_RANGE = "ABSTAIN_OUT_OF_RANGE"
ENGINE_TIMEOUT = "ENGINE_TIMEOUT"
ENGINE_DB_UNAVAILABLE = "ENGINE_DB_UNAVAILABLE"
ENGINE_DB_ERROR = "ENGINE_DB_ERROR"


class ExecutionTimeout(Exception):
    """실행기가 시간 제한(statement_timeout)에 걸렸을 때 던진다.

    run 이 EngineError(ENGINE_TIMEOUT)로 바꿔 올린다.
    """


class EngineError(Exception):
    """DB 접속 실패 같은 실행 환경 오류. 서버 오류로 다룬다 (상태가 아니라 예외).

    원래 예외의 메시지(SQL·값이 들어 있을 수 있음)는 넣지 않는다.
    """

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message
