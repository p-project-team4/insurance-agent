"""One interpretation of the question. Only Python constructs an executable QueryIR."""

from typing import Annotated, Literal, Self

from insurance_common import Month, QueryIR
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from .output_errors import output_error, output_field_errors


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


TimeExpression = Annotated[
    MonthRange | CalendarYear | CalendarMonth | RecentMonths | RelativePeriod,
    Field(discriminator="kind"),
]
InheritedField = Literal["metrics", "dimensions", "group_by", "role", "time_dimension"]


def inherited_value(
    previous: QueryIR | None, field: InheritedField
) -> list[str] | str | None:
    if previous is None:
        return None
    if field == "time_dimension":
        return previous.period.date_type if previous.period else None
    return getattr(previous, field)


# None in ValidationInfo means the interpreter is still constructing its output.
_NO_PREVIOUS_IR = object()


def repeated_slot_updates(
    intent, previous: QueryIR | None, *, empty_scalar: str | None
) -> dict:
    """Clear exact ordinary RESOLVED repetitions in the wire or domain representation."""
    updates = {}
    if previous is None or intent.status != "RESOLVED" or intent.target_change:
        return updates
    for field in intent.inherit:
        explicit = getattr(intent, field)
        if (
            explicit
            and field not in intent.changed_conditions
            and explicit == inherited_value(previous, field)
        ):
            updates[field] = [] if isinstance(explicit, list) else empty_scalar
    return updates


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

    @classmethod
    def validate_for_request(
        cls, output: object, *, reference: IntentConditions | QueryIR | None
    ) -> Self:
        """Bind the output to the server's reference, including a confirmed first query."""
        return cls.model_validate(
            output, context=_NO_PREVIOUS_IR if reference is None else reference
        )

    @model_validator(mode="after")
    def validate_outcome(self, info: ValidationInfo) -> Self:
        self._check_outcome()
        reference = info.context
        if reference is None:
            return self
        if self.status == "RESOLVED":
            if isinstance(reference, IntentConditions):
                intent = self._canonicalize_confirmed(reference)
            else:
                updates = repeated_slot_updates(
                    self,
                    reference if isinstance(reference, QueryIR) else None,
                    empty_scalar=None,
                )
                intent = self.model_copy(update=updates) if updates else self
            intent._check_inheritance(reference)
            return intent
        if self.status == "CLARIFY" and isinstance(reference, QueryIR):
            # Keep exact explicit repetitions for the checkpoint's user-evidence check.
            self._check_inheritance(reference)
        return self

    def _canonicalize_confirmed(self, confirmed: IntentConditions) -> Self:
        # Keep the pending-context contract for interpreters that return domain fields.
        if self.pending_action not in (None, "continue"):
            return self
        inherit = [
            field
            for field in self.inherit
            if not getattr(self, field)
            or getattr(self, field) != getattr(confirmed, field)
        ]
        return (
            self.model_copy(update={"inherit": inherit})
            if inherit != self.inherit
            else self
        )

    def _check_inheritance(self, context: object) -> None:
        ordinary = not (isinstance(context, IntentConditions) or self.target_change)
        previous = context if isinstance(context, QueryIR) else None
        issues = []
        if (
            ordinary
            and "time_expression" in self.changed_conditions
            and self.time_expression
            and self.time_expression.kind == "inherit"
        ):
            issues.append(("period_inherit_changed", ("time_expression", "kind")))
        for field in dict.fromkeys(self.inherit):
            if ordinary and field in self.changed_conditions:
                issues.append(("inherit_changed", (field,)))
            elif explicit := getattr(self, field):
                inherited = inherited_value(previous, field)
                if self.status == "CLARIFY" and explicit == inherited:
                    continue
                code = (
                    "inherit_reference_missing"
                    if ordinary and not inherited
                    else "inherit_overlap"
                )
                issues.append((code, (field,)))
        if issues:
            raise output_field_errors(issues)

    def _check_outcome(self) -> None:
        if self.clarify_options and self.status != "CLARIFY":
            raise output_error("options_require_clarify", ("clarify_options",))
        if self.status == "RESOLVED":
            stop_fields = [
                (field,)
                for field in ("reason", "clarification")
                if getattr(self, field) is not None
            ]
            if stop_fields:
                raise output_error("resolved_has_stop_text", *stop_fields)
            return

        if self.status != "CLARIFY":
            conditions = [
                (field,)
                for field in (*IntentSlots.model_fields, "inherit")
                if getattr(self, field)
            ]
            if conditions:
                raise output_error("stop_has_conditions", *conditions)
        if self.target_change and self.status != "BLOCK":
            raise output_error("target_change_requires_block", ("status",))
        required, unused, code = (
            ("clarification", "reason", "clarify_requires_question")
            if self.status == "CLARIFY"
            else ("reason", "clarification", "stop_requires_reason")
        )
        invalid = []
        if not (getattr(self, required) or "").strip():
            invalid.append((required,))
        if getattr(self, unused) is not None:
            invalid.append((unused,))
        if invalid:
            raise output_error(code, *invalid)
