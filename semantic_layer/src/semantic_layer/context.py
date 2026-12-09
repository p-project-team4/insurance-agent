"""Unified ContextResolver: single merge, SlotOrigin tracking, and snapshot builder."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from typing import Any, Literal

from insurance_common import QueryIR
from pydantic import Field

from .clarification import (
    PendingClarification,
    PeriodEvidence,
    inspect_period_evidence,
)
from .grounding import GROUNDED_FIELDS, CatalogGrounding
from .insurance_meaning import (
    SCOPE_PROPOSAL,
    accepts_scope,
    ambiguous_payment_count,
    personal_payment,
)
from .intent import (
    IntentConditions,
    IntentSlots,
    InterpretedIntent,
    Model,
    MonthRange,
    PersistedSlotOrigin,
    SlotName,
    SlotOp,
    SlotOrigin,
    TimeExpression,
    period_expressions_match,
    resolve_period_bounds,
)
from .models import SemanticRequest

ALL_SLOTS: tuple[SlotName, ...] = (
    "metrics",
    "dimensions",
    "group_by",
    "role",
    "time_expression",
    "time_dimension",
)
REQUIRED_SLOTS: frozenset[SlotName] = frozenset({"metrics", "time_expression"})
OPTIONAL_SLOTS: frozenset[SlotName] = frozenset(
    {"dimensions", "group_by", "role", "time_dimension"}
)

PERIOD_HINT = re.compile(
    r"년|개월|[0-9]월|기간|분기|상반기|하반기|최근|작년|올해|이번\s*달|지난|[0-9]{4}[-./][0-9]{2}"
)
CLEAR_PERIOD = re.compile(r"기간.{0,12}(?:빼|제외|다시 지정|새로 지정)")
_INDICATIVE_GROUP_REF = re.compile(
    r"(?:같은|동일한?|그|이전|기존)\s*(?:그룹|구분|기준|단위)"
)
_INDICATIVE_DIMENSIONS_REF = re.compile(
    r"(?:같은|동일한?|그|이전|기존)\s*(?:표시\s*)?(?:항목|차원)"
)
_OPTIONAL_GROUPING_CLARIFY = re.compile(
    r"(?:월\s*별|그룹).{0,24}(?:전체|합계)|(?:전체|합계).{0,24}(?:월\s*별|그룹)|"
    r"월\s*별로\s*(?:구분|나눠|보여|볼까요)"
)
_NON_OPTIONAL_CLARIFY_CUE = re.compile(
    r"어느\s*(?:기간|지표|역할|기준|시점)|동의|수령|직접|착수|완료|접수|계약"
)
_EXPLICIT_RELATIVE_OR_DATE = re.compile(r"[0-9]|최근|지난|작년|올해|분기|상반기|하반기")
_DIMENSION_MONTH_WORDS = re.compile(
    r"(?:사고\s*발생|사고|지급\s*기준|지급|계약\s*시작|계약)\s*월(?:\s*별|\s*단위|\s*기준)?|"
    r"(?<![0-9])월\s*(?:별|단위)|매\s*월|달\s*마다"
)
_FULL_RANGE_ONLY = re.compile(
    r"(?:전체|전|모든|가용)\s*기간|기간\s*(?:제한|구분)\s*없이"
)
_TEMPORAL_SIGNAL = re.compile(
    r"[0-9]{2,4}\s*년|[0-9]{1,2}\s*월|[0-9]{4}[-./][0-9]{1,2}|[1-4]\s*분기|"
    r"상반기|하반기|연초|연말|년\s*[초말]|"
    r"최근|지난|작년|지난해|재작년|올해|금년|당해|이번\s*달|이달|당월|전월|전년|"
    r"반년|개월|(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|몇|[0-9]+)\s*달|"
    r"부터|까지|[~∼]|동안|이후|이전|이래|전후|기간"
)
_ANAPHORIC_PERIOD_REF = re.compile(
    r"(?:같은|동일한?|그|이전|기존|앞선|방금)\s*(?:기간|조건|시점)|그때|당시|그대로"
)


def has_period_basis(
    question: str,
    expr: TimeExpression,
    *,
    previous_period: TimeExpression | None,
    period_evidence: PeriodEvidence | None = None,
    data_reference_month: str = "2020-06",
    today: date | None = None,
    data_start_month: str | None = None,
) -> bool:
    """Verify period basis without restricting period expressions to a narrow regex allowlist."""
    pe = period_evidence or inspect_period_evidence(question)
    if pe.has_alternative:
        return False

    ref_today = today or date.today()
    # 0. Explicit full-range expression ("전체 기간") is grounded ONLY when requested as all_available.
    if expr.kind == "all_available":
        return bool(_FULL_RANGE_ONLY.search(pe.remaining_text))

    # 1. Valid inherited period from previous_ir (never inherit when user excluded/cleared a period)
    if (
        previous_period is not None
        and not pe.excluded
        and not CLEAR_PERIOD.search(question)
    ):
        if expr.kind == "inherit":
            return True
        if period_expressions_match(
            previous_period,
            expr,
            data_reference_month=data_reference_month,
            today=ref_today,
            data_start_month=data_start_month,
        ):
            return True
        if _ANAPHORIC_PERIOD_REF.search(question):
            return True

    # 2. Inspect remaining text after stripping excluded period clauses and dimension/monthly-group words.
    stripped = _DIMENSION_MONTH_WORDS.sub(" ", pe.remaining_text)
    # 3. Full-range requests without concrete dates cannot silently execute a single reference month.
    without_full_range = _FULL_RANGE_ONLY.sub(" ", stripped)
    return bool(_TEMPORAL_SIGNAL.search(without_full_range))


def validate_period_consistency(
    evidence: str,
    expr: TimeExpression,
    *,
    period_evidence: PeriodEvidence,
    previous_period: TimeExpression | None,
    requires_period: bool,
    data_reference_month: str,
    today: date,
    data_start_month: str | None = None,
) -> Literal["ok", "clarify", "retry"]:
    """Validate semantic consistency between user period evidence and model TimeExpression."""
    if period_evidence.has_alternative:
        return "clarify"

    target = previous_period if expr.kind == "inherit" else expr
    if period_evidence.literal is not None:
        # Relative current-date expressions (올해/작년/이번 달) must be returned as
        # RelativePeriod symbols rather than model-computed calendar dates.
        if period_evidence.literal.kind in ("this_month", "this_year", "last_year"):
            if target is None or target.kind != period_evidence.literal.kind:
                return "retry"
            return "ok"
        if target is None or not period_expressions_match(
            period_evidence.literal,
            target,
            data_reference_month=data_reference_month,
            today=today,
            data_start_month=data_start_month,
        ):
            return "retry"
        return "ok"

    if (
        period_evidence.excluded
        and target is not None
        and any(
            period_expressions_match(
                excluded,
                target,
                data_reference_month=data_reference_month,
                today=today,
                data_start_month=data_start_month,
            )
            for excluded in period_evidence.excluded
        )
    ):
        if has_period_basis(
            evidence,
            target,
            previous_period=None,
            period_evidence=period_evidence,
            data_reference_month=data_reference_month,
            today=today,
            data_start_month=data_start_month,
        ):
            return "retry"
        return "clarify"

    if (
        period_evidence.offset_anchors
        and target is not None
        and any(
            period_expressions_match(
                anchor,
                target,
                data_reference_month=data_reference_month,
                today=today,
                data_start_month=data_start_month,
            )
            for anchor in period_evidence.offset_anchors
        )
    ):
        return "clarify"

    if (requires_period or period_evidence.excluded) and not has_period_basis(
        evidence,
        expr,
        previous_period=previous_period,
        period_evidence=period_evidence,
        data_reference_month=data_reference_month,
        today=today,
        data_start_month=data_start_month,
    ):
        return "clarify"

    return "ok"


def _empty_value(field: SlotName) -> Any:
    return [] if field in ("metrics", "dimensions", "group_by") else None


def _is_empty(value: Any) -> bool:
    return value is None or value == []


def _period_bounds(
    expr: TimeExpression | None,
    *,
    data_reference_month: str = "2020-06",
    today: date | None = None,
    data_start_month: str | None = None,
) -> tuple[str, str] | None:
    try:
        return resolve_period_bounds(
            expr,
            data_reference_month=data_reference_month,
            today=today or date.today(),
            data_start_month=data_start_month,
        )
    except ValueError:
        return None


def _has_indicative_slot_reference(
    field: SlotName, text: str, grounding: CatalogGrounding
) -> bool:
    if field in ("role", "time_dimension"):
        return grounding.has_reference(field, text)
    if field == "group_by":
        return grounding.has_reference("group_by", text) or bool(
            _INDICATIVE_GROUP_REF.search(text)
        )
    if field == "dimensions":
        return grounding.has_reference("dimensions", text) or bool(
            _INDICATIVE_DIMENSIONS_REF.search(text)
        )
    return True


def _is_optional_grouping_clarification(message: str | None) -> bool:
    if not message:
        return False
    return bool(_OPTIONAL_GROUPING_CLARIFY.search(message)) and not bool(
        _NON_OPTIONAL_CLARIFY_CUE.search(message)
    )


def _is_default_basis_clarification(message: str | None) -> bool:
    if not message:
        return False
    if _NON_OPTIONAL_CLARIFY_CUE.search(message):
        return False
    return bool(re.search(r"지급\s*월", message)) and bool(
        re.search(r"사고\s*(?:발생\s*)?월", message)
    )


def _month_axis(
    grounding: CatalogGrounding,
    intent: InterpretedIntent,
    evidence: str,
    confirmed: IntentConditions | None = None,
) -> str | None:
    basis = intent.time_dimension
    if not grounding.supports("time_dimension", basis, evidence):
        if (
            confirmed
            and intent.metrics != confirmed.metrics
            and grounding.supports("metrics", intent.metrics, evidence)
        ):
            return grounding.month_axis(intent.metrics, confirmed.time_dimension)
        if confirmed and confirmed.group_by:
            return (
                grounding.month_axis([], confirmed.group_by[0])
                if len(confirmed.group_by) == 1
                else None
            )
        basis = confirmed.time_dimension if confirmed else None
    metrics = intent.metrics
    if not grounding.supports("metrics", metrics, evidence):
        if confirmed and confirmed.metrics:
            metrics = confirmed.metrics
        elif intent.status == "CLARIFY":
            metrics = []
    return grounding.month_axis(metrics, basis)


class SlotUpdate(Model):
    op: SlotOp = "unspecified"
    value: Any = None
    origin: SlotOrigin | None = None
    ambiguous: bool = False


class TurnPatch(Model):
    updates: dict[SlotName, SlotUpdate] = Field(default_factory=dict)
    invalid_change: bool = False
    missing_inherit: list[SlotName] = Field(default_factory=list)
    clarify_period: bool = False
    period_contradiction: bool = False
    unconfirmed_metric: bool = False
    needs_metric_confirmation: bool | None = None
    metric_evidence_start: int | None = None
    needs_payment_scope_consent: bool | None = None
    converged_metric: bool = False
    converged_scope_consent: bool = False


class ContextBase(Model):
    mode: Literal["fresh", "follow_up", "pending"]
    slots: IntentSlots = Field(default_factory=IntentSlots)
    origins: dict[SlotName, SlotOrigin] = Field(default_factory=dict)
    disputed: list[SlotName] = Field(default_factory=list)
    needs_metric_confirmation: bool = False
    metric_evidence_start: int = 0
    needs_payment_scope_consent: bool | None = None

    @classmethod
    def empty(cls) -> ContextBase:
        return cls(mode="fresh")

    @classmethod
    def from_previous_ir(
        cls,
        ir: QueryIR,
        previous_origins: Mapping[SlotName, PersistedSlotOrigin] | None = None,
    ) -> ContextBase:
        """Build follow-up base from previous QueryIR; preserve persisted origins when supplied."""
        period_expr = (
            MonthRange(kind="range", start=ir.period.start, end=ir.period.end)
            if ir.period
            else None
        )
        slots = IntentSlots(
            metrics=list(ir.metrics),
            dimensions=list(ir.dimensions),
            group_by=list(ir.group_by),
            role=ir.role,
            time_expression=period_expr,
            time_dimension=ir.period.date_type if ir.period else None,
        )
        origins: dict[SlotName, SlotOrigin] = {}
        if previous_origins:
            for field in ALL_SLOTS:
                origin = previous_origins.get(field)
                if origin is None:
                    continue
                val = getattr(slots, field)
                if origin == "cleared" and field in OPTIONAL_SLOTS and _is_empty(val):
                    origins[field] = "cleared"
                elif origin in ("explicit", "inherited") and not _is_empty(val):
                    origins[field] = origin
        return cls(
            mode="follow_up",
            slots=slots,
            origins=origins,
        )

    @classmethod
    def from_pending(cls, pending: PendingClarification) -> ContextBase:
        cond = pending.conditions
        origins: dict[SlotName, SlotOrigin] = dict(cond.origins)
        # Backward compatibility for checkpoints created before SlotOrigin existed:
        # preserve populated confirmed values without fabricating explicit on empty slots.
        for field in ALL_SLOTS:
            if field not in origins and not _is_empty(getattr(cond, field)):
                origins[field] = "explicit"
        return cls(
            mode="pending",
            slots=IntentSlots(
                metrics=list(cond.metrics),
                dimensions=list(cond.dimensions),
                group_by=list(cond.group_by),
                role=cond.role,
                time_expression=cond.time_expression,
                time_dimension=cond.time_dimension,
            ),
            origins=origins,
            disputed=list(cond.disputed_fields),
            needs_metric_confirmation=cond.needs_metric_confirmation,
            metric_evidence_start=cond.metric_evidence_start,
            needs_payment_scope_consent=cond.needs_payment_scope_consent,
        )


class ResolvedContext(Model):
    mode: Literal["fresh", "follow_up", "pending"]
    slots: IntentSlots = Field(default_factory=IntentSlots)
    origins: dict[SlotName, SlotOrigin] = Field(default_factory=dict)
    ambiguous: list[SlotName] = Field(default_factory=list)
    # Preserves inherited time_dimension for processing.normalize even when
    # snapshot origin is 'default' (so default_rules is not spuriously added).
    inherited_time_dimension: str | None = None
    needs_metric_confirmation: bool = False
    metric_evidence_start: int = 0
    needs_payment_scope_consent: bool | None = None

    def to_pending_conditions(
        self,
        *,
        always_return: bool = False,
        clear_metric_snapshot: bool = False,
    ) -> IntentConditions | None:
        """Single snapshot builder: keeps explicit/inherited/cleared, NEVER promotes default."""
        fields: dict[str, Any] = {}
        persisted_origins: dict[SlotName, PersistedSlotOrigin] = {}
        disputed = list(dict.fromkeys(self.ambiguous))
        for field in ALL_SLOTS:
            origin = self.origins.get(field)
            if field in disputed or origin == "default" or origin is None:
                fields[field] = _empty_value(field)
                continue
            if clear_metric_snapshot and field == "metrics":
                fields[field] = []
                continue
            fields[field] = getattr(self.slots, field)
            persisted_origins[field] = origin
        has_state = (
            always_return
            or any(not _is_empty(fields[f]) for f in ALL_SLOTS)
            or bool(persisted_origins)
            or bool(disputed)
            or self.needs_metric_confirmation
            or self.needs_payment_scope_consent is not None
        )
        if not has_state:
            return None
        return IntentConditions(
            **fields,
            origins=persisted_origins,
            disputed_fields=disputed,
            needs_payment_scope_consent=self.needs_payment_scope_consent,
            needs_metric_confirmation=self.needs_metric_confirmation
            and not fields["metrics"],
            metric_evidence_start=self.metric_evidence_start,
        )

    def to_resolved_intent(self, intent: InterpretedIntent) -> InterpretedIntent:
        """Produce a merged InterpretedIntent with inherit=[] for normalization."""
        td = self.slots.time_dimension
        if self.origins.get("time_dimension") == "default":
            # Keep inherited time_dimension if it came from previous_ir,
            # otherwise let processing.normalize() apply the catalog default rule.
            td = self.inherited_time_dimension
        return intent.model_copy(
            update={
                "metrics": list(self.slots.metrics),
                "dimensions": list(self.slots.dimensions),
                "group_by": list(self.slots.group_by),
                "role": self.slots.role,
                "time_expression": self.slots.time_expression,
                "time_dimension": td,
                "inherit": [],
            }
        )


def merge_context(base: ContextBase, patch: TurnPatch) -> ResolvedContext:
    """Single deterministic state-transition merger for fresh, follow-up, and pending turns."""
    merged_slots: dict[str, Any] = {}
    merged_origins: dict[SlotName, SlotOrigin] = {}
    ambiguous: list[SlotName] = []
    inherited_td: str | None = None

    for field in ALL_SLOTS:
        update = patch.updates.get(field, SlotUpdate())
        base_val = getattr(base.slots, field)
        base_origin = base.origins.get(field)

        if update.ambiguous:
            merged_slots[field] = _empty_value(field)
            ambiguous.append(field)
            continue

        if update.op == "set":
            merged_slots[field] = update.value
            merged_origins[field] = update.origin or "explicit"
        elif update.op == "clear":
            merged_slots[field] = _empty_value(field)
            if field in OPTIONAL_SLOTS:
                merged_origins[field] = "cleared"
        elif update.op == "keep":
            if not _is_empty(base_val):
                merged_slots[field] = base_val
                if update.origin is not None:
                    merged_origins[field] = update.origin
                elif base.mode == "follow_up":
                    merged_origins[field] = "inherited"
                else:
                    merged_origins[field] = base_origin or "explicit"
                if field == "time_dimension" and base.mode == "follow_up":
                    inherited_td = base_val
            elif field in OPTIONAL_SLOTS and base_origin == "cleared":
                merged_slots[field] = _empty_value(field)
                merged_origins[field] = "cleared"
            else:
                merged_slots[field] = _empty_value(field)
        else:  # unspecified
            if base.mode == "pending" and field not in base.disputed:
                merged_slots[field] = base_val
                if base_origin is not None:
                    merged_origins[field] = base_origin
            else:
                merged_slots[field] = _empty_value(field)
                if base.mode == "pending" and field in base.disputed:
                    ambiguous.append(field)

    needs_metric_confirmation = (
        patch.needs_metric_confirmation
        if patch.needs_metric_confirmation is not None
        else base.needs_metric_confirmation
    )
    if "metrics" in ambiguous:
        needs_metric_confirmation = True
    elif merged_slots["metrics"]:
        needs_metric_confirmation = False

    metric_evidence_start = (
        patch.metric_evidence_start
        if patch.metric_evidence_start is not None
        else base.metric_evidence_start
    )
    needs_scope = (
        patch.needs_payment_scope_consent
        if patch.needs_payment_scope_consent is not None
        else base.needs_payment_scope_consent
    )

    return ResolvedContext(
        mode=base.mode,
        slots=IntentSlots(**merged_slots),
        origins=merged_origins,
        ambiguous=ambiguous,
        inherited_time_dimension=inherited_td,
        needs_metric_confirmation=needs_metric_confirmation,
        metric_evidence_start=metric_evidence_start,
        needs_payment_scope_consent=needs_scope,
    )


class ContextResolver:
    """Single context resolution entry point for fresh, follow-up, and pending turns."""

    def __init__(self, grounding: CatalogGrounding):
        self.grounding = grounding

    def build_base(
        self,
        request: SemanticRequest,
        *,
        previous_origins: Mapping[SlotName, PersistedSlotOrigin] | None = None,
    ) -> ContextBase:
        if request.pending_clarification is not None:
            return ContextBase.from_pending(request.pending_clarification)
        if request.previous_ir is not None:
            return ContextBase.from_previous_ir(
                request.previous_ir, previous_origins
            )
        return ContextBase.empty()

    def extract_patch(
        self,
        request: SemanticRequest,
        intent: InterpretedIntent,
        base: ContextBase,
        *,
        kind: str | None,
        evidence: str,
        today: date | None = None,
        scope_consented: bool = False,
    ) -> TurnPatch:
        ref_today = today or date.today()
        if base.mode == "pending":
            return self._extract_pending_patch(
                request,
                intent,
                base,
                kind,
                evidence,
                today=ref_today,
                scope_consented=scope_consented,
            )
        return self._extract_non_pending_patch(
            request, intent, base, evidence, today=ref_today
        )

    def _time_dimension_origin(
        self,
        td: str,
        resolved_metrics: list[str],
        evidence: str,
        *,
        inherited: bool = False,
        inherited_origin: SlotOrigin | None = None,
    ) -> SlotOrigin:
        if inherited and inherited_origin in ("explicit", "inherited"):
            return "inherited"
        default_td = self.grounding.default_time_dimension(resolved_metrics)
        if (
            default_td is not None
            and td == default_td
            and not self.grounding.has_reference("time_dimension", evidence)
        ):
            return "default"
        return "inherited" if inherited else "explicit"

    def _extract_non_pending_patch(
        self,
        request: SemanticRequest,
        intent: InterpretedIntent,
        base: ContextBase,
        evidence: str,
        *,
        today: date,
    ) -> TurnPatch:
        patch = TurnPatch()
        edits = set(intent.changed_conditions)
        month_axis = _month_axis(self.grounding, intent, evidence)

        # Determine effective metrics first so time_dimension default check has full context.
        if "metrics" in intent.inherit:
            effective_metrics = list(base.slots.metrics)
        else:
            effective_metrics = list(intent.metrics)

        for field in GROUNDED_FIELDS:
            candidate = getattr(intent, field)
            if field in intent.inherit:
                if base.mode != "follow_up" or (
                    field == "time_dimension" and base.slots.time_dimension is None
                ):
                    patch.missing_inherit.append(field)
                    continue
                if intent.status == "CLARIFY":
                    inherited_val = getattr(base.slots, field)
                    if inherited_val and self.grounding.supports(
                        field, inherited_val, evidence, month_axis=month_axis
                    ):
                        patch.updates[field] = SlotUpdate(
                            op="keep", origin="inherited"
                        )
                    else:
                        patch.updates[field] = SlotUpdate(op="unspecified")
                    continue
                if field == "time_dimension" and base.slots.time_dimension:
                    origin = self._time_dimension_origin(
                        base.slots.time_dimension,
                        effective_metrics,
                        evidence,
                        inherited=True,
                        inherited_origin=base.origins.get("time_dimension"),
                    )
                    patch.updates[field] = SlotUpdate(op="keep", origin=origin)
                else:
                    patch.updates[field] = SlotUpdate(op="keep", origin="inherited")
                continue

            if intent.status == "CLARIFY":
                if candidate:
                    if self.grounding.supports(
                        field, candidate, evidence, month_axis=month_axis
                    ):
                        patch.updates[field] = SlotUpdate(
                            op="set", value=candidate, origin="explicit"
                        )
                    else:
                        patch.updates[field] = SlotUpdate(
                            op="unspecified", ambiguous=(field == "metrics")
                        )
                        if field == "metrics":
                            patch.needs_metric_confirmation = True
                else:
                    patch.updates[field] = SlotUpdate(op="unspecified")
                continue

            # RESOLVED non-pending
            if candidate:
                if self.grounding.disputed(field, candidate, evidence):
                    patch.updates[field] = SlotUpdate(
                        op="unspecified", ambiguous=True
                    )
                    if field == "metrics":
                        patch.needs_metric_confirmation = True
                        patch.metric_evidence_start = 1
                elif field == "time_dimension":
                    inherited_from_prev = (
                        base.mode == "follow_up"
                        and candidate == base.slots.time_dimension
                        and effective_metrics == base.slots.metrics
                        and base.origins.get("time_dimension")
                        in ("explicit", "inherited")
                        and not self.grounding.has_reference(
                            "time_dimension", evidence
                        )
                    )
                    origin = self._time_dimension_origin(
                        candidate,
                        effective_metrics,
                        evidence,
                        inherited=inherited_from_prev,
                        inherited_origin=(
                            base.origins.get("time_dimension")
                            if inherited_from_prev
                            else None
                        ),
                    )
                    patch.updates[field] = SlotUpdate(
                        op="set", value=candidate, origin=origin
                    )
                else:
                    patch.updates[field] = SlotUpdate(
                        op="set", value=candidate, origin="explicit"
                    )
            else:
                if (
                    base.mode == "follow_up"
                    and field in edits
                    and not _is_empty(getattr(base.slots, field))
                ):
                    patch.updates[field] = SlotUpdate(op="clear", origin="cleared")
                else:
                    patch.updates[field] = SlotUpdate(op="unspecified")

        # time_expression handling (non-pending)
        expr = intent.time_expression
        pe = inspect_period_evidence(evidence)
        literal = pe.literal
        if expr is not None and expr.kind == "inherit":
            if base.mode != "follow_up" or base.slots.time_expression is None:
                patch.missing_inherit.append("time_expression")
            elif intent.status == "CLARIFY" and literal is not None:
                patch.updates["time_expression"] = SlotUpdate(
                    op="set", value=literal, origin="explicit"
                )
            elif CLEAR_PERIOD.search(evidence):
                patch.updates["time_expression"] = SlotUpdate(op="clear")
            elif intent.status == "RESOLVED":
                check = validate_period_consistency(
                    evidence,
                    expr,
                    period_evidence=pe,
                    previous_period=base.slots.time_expression,
                    requires_period=self.grounding.requires_period,
                    data_reference_month=request.data_reference_month,
                    today=today,
                    data_start_month=request.data_start_month,
                )
                if check == "retry":
                    patch.period_contradiction = True
                    patch.updates["time_expression"] = SlotUpdate(
                        op="unspecified", ambiguous=True
                    )
                elif check == "clarify":
                    patch.updates["time_expression"] = SlotUpdate(op="unspecified")
                else:
                    # NEW-04: keep inherited period even when utterance contains "같은 기간"
                    patch.updates["time_expression"] = SlotUpdate(
                        op="keep", origin="inherited"
                    )
            else:
                # NEW-04: keep inherited period even when utterance contains "같은 기간"
                patch.updates["time_expression"] = SlotUpdate(
                    op="keep", origin="inherited"
                )
        elif expr is not None:
            prev_bounds = _period_bounds(
                base.slots.time_expression,
                data_reference_month=request.data_reference_month,
                today=today,
                data_start_month=request.data_start_month,
            )
            expr_bounds = _period_bounds(
                expr,
                data_reference_month=request.data_reference_month,
                today=today,
                data_start_month=request.data_start_month,
            )
            # C4: model copied previous_ir year/range verbatim on a follow-up with no new date
            if (
                base.mode == "follow_up"
                and prev_bounds is not None
                and expr_bounds == prev_bounds
                and literal is None
                and not pe.excluded
                and not pe.has_alternative
                and not CLEAR_PERIOD.search(evidence)
            ):
                patch.updates["time_expression"] = SlotUpdate(
                    op="keep", origin="inherited"
                )
            elif intent.status == "CLARIFY":
                if literal is not None:
                    patch.updates["time_expression"] = SlotUpdate(
                        op="set", value=literal, origin="explicit"
                    )
                else:
                    patch.updates["time_expression"] = SlotUpdate(op="unspecified")
            else:
                check = validate_period_consistency(
                    evidence,
                    expr,
                    period_evidence=pe,
                    previous_period=base.slots.time_expression,
                    requires_period=self.grounding.requires_period,
                    data_reference_month=request.data_reference_month,
                    today=today,
                    data_start_month=request.data_start_month,
                )
                if check == "retry":
                    patch.period_contradiction = True
                    patch.updates["time_expression"] = SlotUpdate(
                        op="unspecified", ambiguous=True
                    )
                elif check == "clarify":
                    # B6 / excluded period / alternative period: block execution and clarify period.
                    patch.updates["time_expression"] = SlotUpdate(op="unspecified")
                else:
                    patch.updates["time_expression"] = SlotUpdate(
                        op="set", value=expr, origin="explicit"
                    )
        else:
            if intent.status == "CLARIFY" and literal is not None:
                patch.updates["time_expression"] = SlotUpdate(
                    op="set", value=literal, origin="explicit"
                )
            else:
                patch.updates["time_expression"] = SlotUpdate(op="unspecified")

        return patch

    def _extract_pending_patch(
        self,
        request: SemanticRequest,
        intent: InterpretedIntent,
        base: ContextBase,
        kind: str | None,
        evidence: str,
        *,
        today: date,
        scope_consented: bool = False,
    ) -> TurnPatch:
        pending = request.pending_clarification
        assert pending is not None
        user_evidence = pending.user_evidence(request.question)
        prior = pending.conditions
        edits = set(intent.changed_conditions)
        month_axis = _month_axis(self.grounding, intent, evidence, prior)
        metric_evidence = (
            SCOPE_PROPOSAL
            if (self.grounding.insurance and accepts_scope(pending.prompt, evidence))
            else evidence
        )
        patch = TurnPatch(
            needs_payment_scope_consent=prior.needs_payment_scope_consent,
            metric_evidence_start=prior.metric_evidence_start,
            converged_scope_consent=scope_consented,
        )
        effective_needs_metric = prior.needs_metric_confirmation

        for field in GROUNDED_FIELDS:
            known = getattr(base.slots, field)
            candidate = getattr(intent, field)
            field_evidence = metric_evidence if field == "metrics" else evidence

            if self.grounding.supports(
                field, candidate, field_evidence, month_axis=month_axis
            ):
                patch.updates[field] = SlotUpdate(
                    op="set", value=candidate, origin="explicit"
                )
                if field == "metrics":
                    effective_needs_metric = False
                    patch.needs_metric_confirmation = False
                continue

            if (
                not _is_empty(known)
                and _is_empty(candidate)
                and field in edits
                and self.grounding.supports_removal(field, evidence, known)
            ):
                patch.updates[field] = SlotUpdate(op="clear", origin="cleared")
                continue

            if (
                _is_empty(known)
                and not _is_empty(candidate)
                and intent.status == "RESOLVED"
                and not self.grounding.has_active_ids(field, candidate)
            ):
                # Preserve unknown/inactive catalog IDs so normalization reports RETRY/ABSTAIN.
                patch.updates[field] = SlotUpdate(
                    op="set", value=candidate, origin="explicit"
                )
                continue

            if field == "metrics" and self.grounding.has_reference(
                field, field_evidence
            ):
                # C5.T3: when LLM gets stuck repeating CLARIFY with metrics=[],
                # converge an unambiguous single-metric selection cleanly.
                if (
                    _is_empty(known)
                    and _is_empty(candidate)
                    and intent.status == "CLARIFY"
                    and (
                        selected_metric := self.grounding.unambiguous_metric_selection(
                            field_evidence, pending.prompt.options
                        )
                    )
                    is not None
                ):
                    patch.updates["metrics"] = SlotUpdate(
                        op="set", value=[selected_metric], origin="explicit"
                    )
                    effective_needs_metric = False
                    patch.needs_metric_confirmation = False
                    patch.converged_metric = True
                    continue
                # Explicit conflicting metric choice/alternative/exclusion.
                patch.updates["metrics"] = SlotUpdate(
                    op="unspecified", ambiguous=True
                )
                patch.metric_evidence_start = len(user_evidence)
                patch.needs_metric_confirmation = True
                patch.unconfirmed_metric = True
                continue

            if _is_empty(known):
                if _is_empty(candidate):
                    # C1.T2: capture explicit unambiguous time_dimension even when LLM returns CLARIFY(td='')
                    if (
                        field == "time_dimension"
                        and intent.status == "CLARIFY"
                        and (
                            explicit_td := self.grounding.unambiguous_time_dimension(
                                evidence
                            )
                        )
                        is not None
                    ):
                        patch.updates[field] = SlotUpdate(
                            op="set", value=explicit_td, origin="explicit"
                        )
                        continue
                    patch.updates[field] = SlotUpdate(op="unspecified")
                    continue
                if field == "metrics":
                    earlier = next(
                        (
                            text
                            for text in reversed(
                                user_evidence[prior.metric_evidence_start : -1]
                            )
                            if self.grounding.has_reference(field, text)
                        ),
                        "",
                    )
                    if field not in edits and self.grounding.supports(
                        field, candidate, earlier
                    ):
                        patch.updates[field] = SlotUpdate(
                            op="set", value=candidate, origin="inherited"
                        )
                        continue
                    if (
                        kind == "choice"
                        and field not in edits
                        and not effective_needs_metric
                        and self.grounding.supports("role", intent.role, evidence)
                        and self.grounding.supports_count_choice(candidate, evidence)
                    ):
                        patch.updates[field] = SlotUpdate(
                            op="set", value=candidate, origin="explicit"
                        )
                        continue
                    patch.unconfirmed_metric = True
                    patch.needs_metric_confirmation = True
                    patch.updates[field] = SlotUpdate(
                        op="unspecified", ambiguous=True
                    )
                    continue
                if field in edits:
                    patch.invalid_change = True
                    return patch
                patch.updates[field] = SlotUpdate(op="unspecified")
                continue

            # known is non-empty
            if candidate != known and (
                field in edits or (field == "metrics" and not _is_empty(candidate))
            ):
                patch.invalid_change = True
                return patch

            if intent.status == "RESOLVED" and self.grounding.disputed(
                field, known, evidence
            ):
                patch.updates[field] = SlotUpdate(op="unspecified", ambiguous=True)
                if field == "metrics":
                    patch.needs_metric_confirmation = True
                    patch.metric_evidence_start = len(user_evidence)
                continue

            patch.updates[field] = SlotUpdate(op="keep")

        # Also check disputed candidate on RESOLVED even when known was empty (e.g. role).
        if intent.status == "RESOLVED":
            for field in GROUNDED_FIELDS:
                candidate = getattr(intent, field)
                if (
                    not _is_empty(candidate)
                    and field in patch.updates
                    and not patch.updates[field].ambiguous
                    and self.grounding.disputed(field, candidate, evidence)
                ):
                    patch.updates[field] = SlotUpdate(
                        op="unspecified", ambiguous=True
                    )
                    if field == "metrics":
                        patch.needs_metric_confirmation = True
                        patch.metric_evidence_start = len(user_evidence)

        # time_expression handling (pending)
        old = base.slots.time_expression
        pe = inspect_period_evidence(evidence, old)
        literal = pe.literal
        if literal is not None:
            cand_expr = intent.time_expression
            if (
                cand_expr is not None
                and cand_expr.kind != "inherit"
                and intent.status == "RESOLVED"
                and (
                    (
                        literal.kind in ("this_month", "this_year", "last_year")
                        and cand_expr.kind != literal.kind
                    )
                    or not period_expressions_match(
                        literal,
                        cand_expr,
                        data_reference_month=request.data_reference_month,
                        today=today,
                        data_start_month=request.data_start_month,
                    )
                )
            ):
                patch.period_contradiction = True
                patch.updates["time_expression"] = SlotUpdate(
                    op="unspecified", ambiguous=True
                )
            else:
                patch.updates["time_expression"] = SlotUpdate(
                    op="set", value=literal, origin="explicit"
                )
        elif (
            intent.status == "RESOLVED"
            and intent.time_expression is not None
            and intent.time_expression.kind == "all_available"
            and request.data_start_month is not None
            and not pe.has_alternative
            and not pe.offset_anchors
            and _FULL_RANGE_ONLY.search(pe.remaining_text)
        ):
            patch.updates["time_expression"] = SlotUpdate(
                op="set", value=intent.time_expression, origin="explicit"
            )
        elif CLEAR_PERIOD.search(evidence):
            patch.updates["time_expression"] = SlotUpdate(op="clear")
        elif (
            pe.has_alternative
            or pe.excluded
            or pe.offset_anchors
            or (
                PERIOD_HINT.search(evidence)
                and (
                    old is None
                    or intent.time_expression is None
                    or not period_expressions_match(
                        old,
                        intent.time_expression,
                        data_reference_month=request.data_reference_month,
                        today=today,
                        data_start_month=request.data_start_month,
                    )
                    or _EXPLICIT_RELATIVE_OR_DATE.search(evidence)
                )
            )
        ):
            patch.updates["time_expression"] = SlotUpdate(
                op="unspecified", ambiguous=True
            )
            patch.clarify_period = True
        elif old is not None:
            if (
                kind is None
                and intent.time_expression is not None
                and intent.time_expression.kind != "inherit"
                and not period_expressions_match(
                    old,
                    intent.time_expression,
                    data_reference_month=request.data_reference_month,
                    today=today,
                    data_start_month=request.data_start_month,
                )
            ):
                patch.updates["time_expression"] = SlotUpdate(
                    op="unspecified", ambiguous=True
                )
                patch.clarify_period = True
            else:
                patch.updates["time_expression"] = SlotUpdate(op="keep")
        elif intent.time_expression is not None and not PERIOD_HINT.search(evidence):
            patch.updates["time_expression"] = SlotUpdate(
                op="unspecified", ambiguous=True
            )
            patch.clarify_period = True
        else:
            patch.updates["time_expression"] = SlotUpdate(op="unspecified")

        # Verify needs_metric_confirmation across allowed evidence window.
        metric_update = patch.updates["metrics"]
        effective_metrics = (
            metric_update.value
            if metric_update.op == "set"
            else (base.slots.metrics if metric_update.op == "keep" else [])
        )
        checked_evidence = [*user_evidence[:-1], metric_evidence]
        if (
            effective_needs_metric
            and not patch.unconfirmed_metric
            and not _is_empty(effective_metrics)
            and self.grounding.has_active_ids("metrics", effective_metrics)
            and not any(
                self.grounding.supports("metrics", effective_metrics, text)
                for text in checked_evidence[prior.metric_evidence_start :]
            )
        ):
            patch.unconfirmed_metric = True
            patch.updates["metrics"] = SlotUpdate(op="unspecified", ambiguous=True)

        # Pending inherit check (#71 + C6: optional empty slots allowed unless the current turn
        # has a valid slot-specific indicative reference; never confuse past group_by with dimensions).
        for field in intent.inherit:
            update = patch.updates.get(field, SlotUpdate())
            if update.op in ("set", "clear", "keep"):
                continue
            base_val = getattr(base.slots, field)
            if not _is_empty(base_val):
                patch.updates[field] = SlotUpdate(op="keep")
                continue
            if field in OPTIONAL_SLOTS:
                if base.origins.get(field) == "cleared":
                    patch.updates[field] = SlotUpdate(op="keep", origin="cleared")
                    continue
                if not _has_indicative_slot_reference(field, evidence, self.grounding):
                    patch.updates[field] = SlotUpdate(op="keep")
                    continue
            patch.missing_inherit.append(field)

        return patch


ConvergenceReason = Literal[
    "metric_selection",
    "scope_consent",
    "unrequested_optional_grouping",
    "applicable_default_time_dimension",
]


def can_converge_clarify(
    request: SemanticRequest,
    intent: InterpretedIntent,
    base: ContextBase,
    patch: TurnPatch,
    resolved: ResolvedContext,
    grounding: CatalogGrounding,
    *,
    evidence: str,
    scope_needed: bool,
    today: date,
) -> ConvergenceReason | None:
    """Strictly gated CLARIFY->RESOLVED convergence for provably resolved pending/default turns.

    Never promotes arbitrary CLARIFY outputs solely because metrics and period are filled.
    """
    if intent.status != "CLARIFY" or intent.target_change:
        return None
    if (
        patch.invalid_change
        or patch.clarify_period
        or patch.period_contradiction
        or patch.unconfirmed_metric
        or patch.missing_inherit
    ):
        return None
    if (
        resolved.ambiguous
        or resolved.needs_metric_confirmation
        or scope_needed
        or resolved.needs_payment_scope_consent is True
    ):
        return None
    if not resolved.slots.metrics or not grounding.has_active_ids(
        "metrics", resolved.slots.metrics
    ):
        return None
    if grounding.requires_period and resolved.slots.time_expression is None:
        return None

    pending = request.pending_clarification
    evidence_texts = (
        pending.user_evidence(request.question) if pending is not None else [evidence]
    )
    if any(grounding.mentions_unsupported_time_basis(t) for t in evidence_texts):
        return None
    if grounding.insurance and (
        ambiguous_payment_count(evidence)
        or (personal_payment(evidence) and not patch.converged_scope_consent)
    ):
        return None
    for field in GROUNDED_FIELDS:
        val = getattr(resolved.slots, field)
        if not _is_empty(val) and grounding.disputed(field, val, evidence):
            return None

    # Verify resolved period does not contradict current utterance evidence.
    if resolved.slots.time_expression is not None:
        prior_period = base.slots.time_expression if pending is not None else None
        pe = inspect_period_evidence(evidence, prior_period)
        if pe.has_alternative or pe.offset_anchors:
            return None
        if pe.literal is not None and (
            (
                pe.literal.kind in ("this_month", "this_year", "last_year")
                and resolved.slots.time_expression.kind != pe.literal.kind
            )
            or not period_expressions_match(
                pe.literal,
                resolved.slots.time_expression,
                data_reference_month=request.data_reference_month,
                today=today,
                data_start_month=request.data_start_month,
            )
        ):
            return None
        if pe.excluded and any(
            period_expressions_match(
                ex,
                resolved.slots.time_expression,
                data_reference_month=request.data_reference_month,
                today=today,
                data_start_month=request.data_start_month,
            )
            for ex in pe.excluded
        ):
            return None

    # 1. C5.T3: unambiguous single-metric selection resolved pending choice.
    if pending is not None and patch.converged_metric:
        return "metric_selection"

    # 2. C1.T3: explicit payment scope consent resolved pending scope gate and all required slots are set.
    if (
        pending is not None
        and patch.converged_scope_consent
        and resolved.needs_payment_scope_consent is False
        and resolved.slots.metrics == ["paid_amount_sum"]
    ):
        return "scope_consent"

    # Optional-slot over-CLARIFY guards never fire when model explicitly asked for free input or options.
    if intent.requires_input or intent.clarify_options:
        return None

    # 3. D1: pending turn where all requested slots are confirmed and model only asked unrequested grouping.
    if (
        pending is not None
        and not resolved.slots.group_by
        and not base.slots.group_by
        and not any(grounding.has_reference("group_by", t) for t in evidence_texts)
        and _is_optional_grouping_clarification(intent.clarification)
    ):
        return "unrequested_optional_grouping"

    # 4. D3: catalog has a unique default_time_dimension, user mentioned no time basis,
    # and model only hesitated between time dimensions (keeps origin != explicit so default never promotes).
    default_td = grounding.default_time_dimension(resolved.slots.metrics)
    if (
        default_td is not None
        and resolved.origins.get("time_dimension") in (None, "default")
        and not grounding.has_reference("time_dimension", evidence)
        and intent.time_dimension in (None, default_td)
        and _is_default_basis_clarification(intent.clarification)
    ):
        return "applicable_default_time_dimension"

    return None
