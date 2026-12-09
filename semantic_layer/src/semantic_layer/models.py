from typing import Literal

from insurance_common import InternalStatus, Month, Period, QueryIR
from pydantic import Field, model_validator

from .clarification import PendingClarification
from .intent import IntentConditions, Model

__all__ = ["Month", "Period", "QueryIR", "SemanticRequest", "SemanticResult"]


class SemanticRequest(Model):
    question: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    data_reference_month: Month = "2020-06"
    data_start_month: Month | None = None
    data_ranges: dict[str, tuple[Month, Month] | None] | None = Field(
        default=None, exclude=True
    )
    pending_clarification: PendingClarification | None = None
    previous_ir: QueryIR | None = None
    attempted_ir: QueryIR | None = None
    feedback: list[str] = Field(default_factory=list)


class SemanticResult(Model):
    status: Literal["RESOLVED", "CLARIFY", "BLOCK", "ABSTAIN", InternalStatus.RETRY]
    query_ir: QueryIR | None = None
    applied_rules: list[str] = Field(default_factory=list)
    semantic_rules: list[str] = Field(default_factory=list)
    default_rules: list[str] = Field(default_factory=list)
    constraint_rules: list[str] = Field(default_factory=list)
    time_basis: str | None = None
    attempted_ir: QueryIR | None = None
    pending_conditions: IntentConditions | None = None
    starts_new_question: bool = False
    requires_input: bool = False
    clarify_options: list[str] = Field(default_factory=list)
    clarification: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def check_status(self):
        if (self.status == "RESOLVED") != (self.query_ir is not None):
            raise ValueError("RESOLVED에만 Query IR이 필요합니다.")
        if self.pending_conditions and self.status not in ("CLARIFY", "RESOLVED"):
            raise ValueError("부분 조건은 해석 또는 재질문에만 포함할 수 있습니다.")
        if self.clarify_options and self.status != "CLARIFY":
            raise ValueError("미결 조건과 선택지는 CLARIFY에만 포함할 수 있습니다.")
        if self.status == "CLARIFY" and not (self.clarification or "").strip():
            raise ValueError("CLARIFY에는 재질문이 필요합니다.")
        if self.attempted_ir is not None and self.status != InternalStatus.RETRY:
            raise ValueError("실패 IR은 RETRY에만 포함할 수 있습니다.")
        if (
            self.status in ("BLOCK", "ABSTAIN", InternalStatus.RETRY)
            and not (self.reason or "").strip()
        ):
            raise ValueError("실패 상태에는 이유가 필요합니다.")
        return self
