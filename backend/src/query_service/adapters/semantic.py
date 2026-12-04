"""시맨틱 레이어 어댑터: semantic_layer.resolve(SemanticRequest, interpreter) → Interpretation.

| SemanticResult.status | 그래프 처리                 | reason_code      |
|-----------------------|-----------------------------|------------------|
| RESOLVED              | query_ir를 들고 engine으로  | -                |
| CLARIFY               | 그대로 응답 (clarification) | CLARIFY_SEMANTIC |
| BLOCK                 | 그대로 응답 (reason)        | BLOCK_SEMANTIC   |
| ABSTAIN               | 그대로 응답 (reason)        | ABSTAIN_SEMANTIC |

SemanticResult에 사유 코드가 없어 상태별 일반 코드를 쓴다.

interpreter는 semantic_layer.service.Interpreter (prompt, request_json) → SemanticResult 형식이다.
테스트는 가짜 함수를 넣고, 실제 Claude는 wiring.default_components()가 환경변수로 켠다.
"""

from __future__ import annotations

from pathlib import Path

from semantic_layer import SemanticRequest, SemanticResult, resolve
from semantic_layer.service import BUNDLED_CATALOG, Interpreter

from query_service import config
from query_service.contracts import InternalStatus, ReasonCode, Status
from query_service.ports import Interpretation, QueryIR

STOP_REASON = {
    "CLARIFY": ReasonCode.CLARIFY_SEMANTIC,
    "BLOCK": ReasonCode.BLOCK_SEMANTIC,
    "ABSTAIN": ReasonCode.ABSTAIN_SEMANTIC,
}


def default_reference_month() -> str:
    """상대 기간('최근 3개월' 등)을 풀 기준 월. 데이터 마지막 월(config.DATA_END)을 쓴다."""
    return f"{config.DATA_END:%Y-%m}"


def to_interpretation(result: SemanticResult) -> Interpretation:
    """SemanticResult → Interpretation. RESOLVED만 진행, 나머지는 그대로 응답."""
    if result.status == "RESOLVED":
        return Interpretation(
            status=InternalStatus.RESOLVED,
            query_ir=result.query_ir,
            applied_rules=list(result.applied_rules),
        )
    message = result.clarification if result.status == "CLARIFY" else result.reason
    return Interpretation(
        status=Status(result.status),
        reason_code=STOP_REASON[result.status].value,
        message=message,
        applied_rules=list(result.applied_rules),
    )


class SemanticLayerInterpreter:
    """QueryInterpreter 구현. semantic_layer.resolve를 부르고 결과를 Interpretation으로 바꾼다."""

    def __init__(
        self,
        interpreter: Interpreter,
        *,
        data_reference_month: str | None = None,
        catalog_dir: Path = BUNDLED_CATALOG,
    ) -> None:
        self.interpreter = interpreter
        self.data_reference_month = data_reference_month or default_reference_month()
        self.catalog_dir = catalog_dir

    def interpret(
        self,
        question: str,
        target: str | None,
        history: list[dict],
        previous_ir: QueryIR | None,
        feedback: list[str],
    ) -> Interpretation:
        if not target:
            return Interpretation(
                status=Status.CLARIFY,
                reason_code=ReasonCode.CLARIFY_NO_TARGET.value,
                message="조사 대상(가명 ID)을 먼저 지정해 주세요.",
            )
        # TODO(재해석): SemanticRequest에 feedback 필드가 없어(extra=forbid)
        #   실패 사유를 아직 못 넘긴다. semantic_layer가 feedback(이전 실패 사유 코드 목록)을
        #   받게 되면 여기서 넣는다.
        request = SemanticRequest(
            question=question,
            target_id=target,
            data_reference_month=self.data_reference_month,
            previous_ir=previous_ir,
        )
        result = resolve(request, self.interpreter, catalog_dir=self.catalog_dir)
        return to_interpretation(result)
