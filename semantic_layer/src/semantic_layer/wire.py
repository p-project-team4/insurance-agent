"""Safe normalization helpers at the LLM Wire / domain validation boundary."""

from __future__ import annotations

import re
from typing import Literal

from insurance_common import QueryIR

from .clarification import PendingClarification, explicit_period
from .grounding import CatalogGrounding
from .insurance_meaning import accepts_scope, blocks_scope_reset, compact
from .intent import InheritedField, inherited_value

_POLITE_TAIL = re.compile(
    r"(?:으로|로|만)?(?:조회|집계|확인)?(?:해주세요|해줘|볼게요|부탁해요|요)?[?.!？\s]*$"
)


def _strip_polite(text: str) -> str:
    return _POLITE_TAIL.sub("", compact(text))


def _compatible_time_dimension(
    grounding: CatalogGrounding, metrics: list[str], dimension: str | None
) -> bool:
    if not dimension or not metrics or not grounding.has_active_ids("metrics", metrics):
        return True
    catalog = grounding.catalog
    return all(dimension in catalog.metrics[m].allowed_filters for m in metrics)


def resolve_inherit_changed_updates(
    intent,
    previous: QueryIR | None,
    *,
    question: str | None = None,
    grounding: CatalogGrounding | None = None,
) -> dict[str, object]:
    """Resolve inherit ∩ changed_conditions ONLY when utterance/catalog context confirms the change."""
    if (
        previous is None
        or question is None
        or grounding is None
        or intent.status != "RESOLVED"
        or intent.target_change
    ):
        return {}
    overlap = [
        field
        for field in dict.fromkeys(intent.inherit)
        if field in intent.changed_conditions
    ]
    if not overlap:
        return {}

    new_metrics = intent.metrics or (
        previous.metrics if "metrics" in intent.inherit else []
    )
    resolved: set[InheritedField] = set()
    for field in overlap:
        explicit = getattr(intent, field)
        prev_val = inherited_value(previous, field)
        if not explicit or explicit == prev_val:
            continue
        if field == "time_dimension":
            if grounding.supports("time_dimension", explicit, question) and not grounding.disputed(
                "time_dimension", explicit, question
            ):
                resolved.add(field)
                continue
            prev_basis = previous.period.date_type if previous.period else None
            metrics_changed = (
                bool(new_metrics)
                and new_metrics != previous.metrics
                and grounding.has_active_ids("metrics", new_metrics)
                and (
                    "metrics" in intent.changed_conditions
                    or grounding.supports("metrics", new_metrics, question)
                )
            )
            if (
                metrics_changed
                and prev_basis
                and not _compatible_time_dimension(grounding, new_metrics, prev_basis)
                and explicit == grounding.default_time_dimension(new_metrics)
            ):
                resolved.add(field)
        else:
            axis = grounding.month_axis(new_metrics, intent.time_dimension or None)
            if grounding.supports(field, explicit, question, month_axis=axis) and not grounding.disputed(
                field, explicit, question
            ):
                resolved.add(field)

    if not resolved:
        return {}
    return {
        "inherit": [field for field in intent.inherit if field not in resolved],
    }


def infer_pending_action(
    pending: PendingClarification,
    question: str,
    evidence: str,
    grounding: CatalogGrounding,
) -> Literal["continue"] | None:
    """Conservatively infer 'continue' when pending_action is omitted on unambiguous pending replies.

    Never defaults ambiguous free-form questions or privacy-isolated turns to 'continue'.
    """
    if not pending.original_question:
        return None
    if grounding.insurance:
        if accepts_scope(pending.prompt, evidence):
            return "continue"
        refers_to_basis = grounding.has_reference(
            "time_dimension", question
        ) and not grounding.has_reference("metrics", question)
        if blocks_scope_reset(pending, question, refers_to_basis=refers_to_basis):
            return "continue"
    # Bare period fragment answering a pending missing period (with no new metric mention).
    if (
        pending.conditions.time_expression is None
        and explicit_period(question) is not None
        and not grounding.has_reference("metrics", question)
    ):
        fragment = _strip_polite(question)
        if re.fullmatch(r"(?:기간[은을]?)?[0-9년월부터까지~. -]+", fragment):
            return "continue"
    # Bare single-basis fragment (e.g. "지급월 기준") with no metric mention.
    if (
        (
            pending.conditions.time_dimension is None
            or grounding.has_reference("time_dimension", pending.prompt.message)
        )
        and grounding.has_reference("time_dimension", question)
        and not grounding.has_reference("metrics", question)
        and explicit_period(question) is None
    ):
        fragment = _strip_polite(question)
        if len(fragment) <= 12:
            return "continue"
    return None
