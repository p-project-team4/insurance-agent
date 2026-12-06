"""One interpretation of the question. Only Python constructs an executable QueryIR."""

from typing import Literal, Self

from insurance_common import Month
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MonthRange(Model):
    kind: Literal["range"]
    start: Month
    end: Month


class CalendarYear(Model):
    kind: Literal["year"]
    year: int = Field(ge=1, le=9999, strict=True)


class CalendarMonth(Model):
    kind: Literal["month"]
    month: Month


class RecentMonths(Model):
    kind: Literal["recent_months"]
    value: int = Field(ge=1, strict=True)


class RelativePeriod(Model):
    kind: Literal["this_year", "last_year", "this_month", "inherit"]


TimeExpression = (
    MonthRange | CalendarYear | CalendarMonth | RecentMonths | RelativePeriod
)
InheritedField = Literal["metrics", "dimensions", "group_by", "role", "time_dimension"]


class IntentSlots(Model):
    """Explicit logical conditions, possibly incomplete; never an executable IR."""

    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    role: Literal["insured", "victim"] | None = None
    time_expression: TimeExpression | None = None
    time_dimension: str | None = None


class IntentConditions(IntentSlots):
    """Checkpoint-only evidence requirement, outside the model output schema."""

    needs_metric_confirmation: bool = False
    metric_evidence_start: int = Field(default=0, ge=0)


class InterpretedIntent(IntentSlots):
    status: Literal["RESOLVED", "CLARIFY", "BLOCK", "ABSTAIN"]
    requires_input: bool = False
    clarify_options: list[str] = Field(default_factory=list)
    changed_conditions: list[InheritedField | Literal["time_expression"]] = Field(
        default_factory=list
    )
    pending_action: Literal["continue", "new_question", "cancel"] | None = None
    inherit: list[InheritedField] = Field(default_factory=list)
    target_change: bool = False
    clarification: str | None = None
    reason: str | None = None
    applied_rules: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_outcome(self, info: ValidationInfo) -> Self:
        if self.clarify_options and self.status != "CLARIFY":
            raise ValueError("선택지는 CLARIFY에만 포함할 수 있습니다.")
        if self.status == "RESOLVED":
            if self.reason is not None or self.clarification is not None:
                raise ValueError("정상 해석에 중단 사유나 재질문을 담을 수 없습니다.")
            repeated = [field for field in self.inherit if getattr(self, field)]
            if repeated:
                confirmed = info.context
                if (
                    not isinstance(confirmed, IntentConditions)
                    or self.pending_action not in (None, "continue")
                    or any(getattr(self, f) != getattr(confirmed, f) for f in repeated)
                ):
                    raise ValueError("명시한 조건을 동시에 계승할 수 없습니다.")
                # Only an exact restatement of a confirmed pending value is redundant.
                self.inherit = [
                    field for field in self.inherit if field not in repeated
                ]
            return self

        if self.status != "CLARIFY" and any(
            (
                self.metrics,
                self.dimensions,
                self.group_by,
                self.role,
                self.inherit,
                self.time_expression,
                self.time_dimension,
            )
        ):
            raise ValueError("중단 상태에는 조회 조건을 포함할 수 없습니다.")
        if self.target_change and self.status != "BLOCK":
            raise ValueError("대상 변경 시 BLOCK이 필요합니다.")
        if self.status == "CLARIFY":
            if not (self.clarification or "").strip() or self.reason is not None:
                raise ValueError("CLARIFY에는 사용자에게 전달할 재질문이 필요합니다.")
        elif not (self.reason or "").strip() or self.clarification is not None:
            raise ValueError("BLOCK 및 ABSTAIN에는 중단 사유가 필요합니다.")
        return self
