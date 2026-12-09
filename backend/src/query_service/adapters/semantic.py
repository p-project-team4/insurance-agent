"""Semantic Layer의 내부 재해석 신호와 공개 응답 상태를 그래프에 연결한다."""


from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from semantic_layer import SemanticRequest, SemanticResult, resolve
from semantic_layer.clarification import PendingClarification
from semantic_layer.service import INSURANCE_CATALOG, Interpreter

from query_service import config
from query_service.contracts import InternalStatus, ReasonCode, SemanticEvidence, Status
from query_service.ports import Interpretation, QueryIR

STOP_REASON = {
    "CLARIFY": ReasonCode.CLARIFY_SEMANTIC,
    "BLOCK": ReasonCode.BLOCK_SEMANTIC,
    "ABSTAIN": ReasonCode.ABSTAIN_SEMANTIC,
}


def default_start_month() -> str:
    """가용 데이터 시작 월(config.DATA_START). '전체 기간' 해석 계약용 메타데이터다."""
    return f"{config.DATA_START:%Y-%m}"


def default_reference_month() -> str:
    """상대 기간('최근 3개월' 등)을 풀 기준 월. 데이터 마지막 월(config.DATA_END)을 쓴다."""
    return f"{config.DATA_END:%Y-%m}"


def to_interpretation(result: SemanticResult) -> Interpretation:
    evidence = SemanticEvidence(
        semantic_rules=result.semantic_rules,
        default_rules=result.default_rules,
        constraint_rules=result.constraint_rules,
        time_basis=result.time_basis,
    )
    if result.status == InternalStatus.RESOLVED:
        return Interpretation(
            status=InternalStatus.RESOLVED, query_ir=result.query_ir,
            pending_conditions=result.pending_conditions,
            applied_rules=list(result.applied_rules), semantic=evidence,
        )
    if result.status == InternalStatus.RETRY:
        return Interpretation(
            status=InternalStatus.RETRY, attempted_ir=result.attempted_ir,
            reason_code=ReasonCode.RETRY_SEMANTIC.value, message=result.reason,
        )
    message = result.clarification if result.status == "CLARIFY" else result.reason
    return Interpretation(
        status=Status(result.status),
        reason_code=STOP_REASON[result.status].value,
        message=message,
        applied_rules=list(result.applied_rules),
        semantic=evidence,
        pending_conditions=result.pending_conditions,
        clarify_options=result.clarify_options,
        requires_input=result.requires_input,
    )


_UNSET = object()


class SemanticLayerInterpreter:
    """QueryInterpreter 구현. semantic_layer.resolve를 부르고 결과를 Interpretation으로 바꾼다."""

    def __init__(
        self,
        interpreter: Interpreter,
        *,
        data_reference_month: str | None = None,
        data_start_month: str | None | object = _UNSET,
        catalog_dir: Path = INSURANCE_CATALOG,
    ) -> None:
        self.interpreter = interpreter
        self.data_reference_month = data_reference_month or default_reference_month()
        self.data_start_month: str | None = (
            default_start_month() if data_start_month is _UNSET else data_start_month
        )
        self.catalog_dir = catalog_dir

    def interpret(
        self,
        question: str,
        target: str | None,
        history: list[dict],
        previous_ir: QueryIR | None,
        feedback: list[str],
        attempted_ir: QueryIR | None = None,
        pending_clarification: PendingClarification | None = None,
        previous_origins: dict[str, str] | None = None,
        *,
        data_reference_month: str | None | object = _UNSET,
        data_start_month: str | None | object = _UNSET,
        data_ranges: dict[str, tuple[str, str] | None] | None | object = _UNSET,
    ) -> Interpretation:
        if not target:
            return Interpretation(
                status=Status.CLARIFY,
                reason_code=ReasonCode.CLARIFY_NO_TARGET.value,
                message="조사 대상(가명 ID)을 먼저 지정해 주세요.",
            )
        ref_month = (
            self.data_reference_month
            if data_reference_month is _UNSET or data_reference_month is None
            else data_reference_month
        )
        start_month = (
            self.data_start_month if data_start_month is _UNSET else data_start_month
        )
        ranges = None if data_ranges is _UNSET else data_ranges
        request = SemanticRequest(
            question=question,
            target_id=target,
            data_reference_month=ref_month,
            data_start_month=start_month,
            data_ranges=ranges,
            previous_ir=previous_ir,
            pending_clarification=pending_clarification,
            attempted_ir=attempted_ir,
            feedback=feedback,
        )
        result = resolve(
            request,
            self.interpreter,
            catalog_dir=self.catalog_dir,
            defer_new_question=True,
            previous_origins=previous_origins,
        )
        return replace(to_interpretation(result), starts_new_question=result.starts_new_question)
