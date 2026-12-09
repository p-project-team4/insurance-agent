"""Identify evidence for interpreted slots in user text."""

import re
from collections.abc import Mapping, Sequence
from unicodedata import normalize

from .catalog_models import CatalogItem, ConstraintRule, LogicalCatalog
from .clarification import explicit_period
from .insurance_meaning import (
    ALTERNATIVE,
    EXCLUSION,
    PARTICLE,
    ambiguous_payment_count,
    daily_grain,
    personal_payment,
    unsupported_metric,
)
from .insurance_meaning import (
    compact as _compact,
)
from .intent import InheritedField

GROUNDED_FIELDS: tuple[InheritedField, ...] = (
    "group_by",
    "dimensions",
    "role",
    "time_dimension",
    "metrics",
)

_ROLES = {"insured": ("피보험자",), "victim": ("피해자",)}
_GROUP_SUFFIX = re.compile(r"(?:별|단위|(?:으?로)?(?:구분|묶|그룹))")
_GROUP_CUE = re.compile(r"월별|달마다|월단위|그룹|구분|단위|묶")
_GROUP_WORD = re.compile(r"그룹|묶|월구분|집계단위")
_MONTHLY = re.compile(r"(?<![가-힣])(?:월\s*별|달\s*마다|월\s*단위|매\s*월)")
_DISPLAY = re.compile(r"항목|표시")
_DISPLAY_WORD = re.compile(r"표시항목|항목표시|표시할항목|차원")
_BASIS = re.compile(r"기준")
_UNSUPPORTED_TIME_BASIS = re.compile(
    r"조사(?:착수|완료|시작|종료)|착수(?:월|일|시점)|완료(?:월|일|시점)|"
    r"청구접수|접수(?:월|일|시점)|계약(?:시작|체결|일|월)"
)
_REMOVAL = re.compile(PARTICLE + r"(?:없이|빼(?!지)|(?:제외|해제)(?!하지))")
_COUNT_SUFFIX = re.compile(r"(?:건수|몇건)$")
_NON_AMOUNT_SUFFIX = re.compile(r"월|일|건수|몇건")
_REMOVAL_CUES = {
    "group_by": re.compile(
        r"월별(?:구분|집계|표시)?|월구분|월단위|그룹(?:별|화|구분)?|^구분"
    ),
    "dimensions": _DISPLAY,
    "role": re.compile("역할(?:구분|조건)?"),
    "time_dimension": re.compile(r"(?:시간|기간|날짜)기준"),
    "metrics": re.compile("지표"),
}
_COUNT_QUESTION = PARTICLE + r"(?:모두|총|전체)?(?:몇건|건수)"


def _active_terms(definitions: Mapping[str, CatalogItem]) -> dict[str, tuple[str, ...]]:
    return {
        key: tuple(
            sorted({_compact(term) for term in (item.name, *item.synonyms)} - {""})
        )
        for key, item in definitions.items()
        if item.status == "active"
    }


class CatalogGrounding:
    def __init__(self, catalog: LogicalCatalog):
        self._catalog = catalog
        self.catalog = catalog
        self.insurance = "payment_attribution_scope" in catalog.active_semantic_rule_ids
        self.requires_period = any(
            isinstance(rule, ConstraintRule)
            and rule.status == "active"
            and rule.params.check == "period_required"
            and not any(rule.scope.model_dump().values())
            for rule in catalog.rules.values()
        )
        self._metrics = _active_terms(catalog.metrics)
        self._dimensions = _active_terms(catalog.dimensions)
        self._monthly_dimensions = {
            key
            for key, dimension in catalog.dimensions.items()
            if key in self._dimensions
            and dimension.type == "time"
            and dimension.groupable
            and "month" in dimension.type_params.aggregation_grains
        }
        self._count_subjects = {
            key: {
                alias[: suffix.start()]
                for alias in aliases
                if (suffix := _COUNT_SUFFIX.search(alias)) and suffix.start()
            }
            for key, aliases in self._metrics.items()
        }
        self._metric_patterns = {
            key: [
                re.compile(re.escape(subject) + _COUNT_QUESTION) for subject in subjects
            ]
            for key, subjects in self._count_subjects.items()
        }

    def _terms(self, field: InheritedField) -> dict[str, tuple[str, ...]]:
        if field == "metrics":
            return self._metrics
        if field == "role":
            return _ROLES
        return self._dimensions

    def has_active_ids(self, field: InheritedField, value: str | list[str]) -> bool:
        values = [value] if isinstance(value, str) else value
        return all(item in self._terms(field) for item in values)

    def exact_metric(self, text: str) -> str | None:
        """Use literal names only for the standalone-question shortcut."""
        text = _compact(text)
        ids = [key for key, aliases in self._metrics.items() if text in aliases]
        return ids[0] if len(ids) == 1 else None

    def _mentions(self, field: InheritedField, text: str) -> list[tuple[str, int, int]]:
        mentions = {
            (key, match.start(), match.end())
            for key, aliases in self._terms(field).items()
            for alias in aliases
            for match in re.finditer(re.escape(alias), text)
        }
        if field == "metrics":
            mentions.update(
                (key, match.start(), match.end())
                for key, patterns in self._metric_patterns.items()
                for pattern in patterns
                for match in pattern.finditer(text)
            )
            dimension_mentions = self._mentions("time_dimension", text)
            mentions = {
                (key, start, end)
                for key, start, end in mentions
                if self._catalog.metrics[key].calculation.operation
                in {"count_rows", "count_distinct"}
                or (
                    not _NON_AMOUNT_SUFFIX.match(text[end:])
                    and not any(
                        left < end and start < right
                        for _, left, right in dimension_mentions
                    )
                )
            }
        # A longer business term can contain the name of a different slot value.
        return [
            (key, start, end)
            for key, start, end in mentions
            if not any(
                left <= start and end <= right and (left, right) != (start, end)
                for _, left, right in mentions
            )
        ]

    def mentions_metric(self, metric: str, text: str) -> bool:
        return any(
            key == metric for key, _, _ in self._mentions("metrics", _compact(text))
        )

    def supports_count_choice(self, value: list[str], evidence: str) -> bool:
        """A selected role option can refer to the count subject without restating the aggregate."""
        text = _compact(evidence)
        subjects = {
            key
            for key, names in self._count_subjects.items()
            if any(name in text for name in names)
        }
        return len(subjects) == 1 and subjects == set(value)

    def supports(
        self,
        field: InheritedField,
        value: str | list[str] | None,
        evidence: str,
        *,
        month_axis: str | None = None,
    ) -> bool:
        if not value:
            return False
        text = _compact(evidence)
        values = {value} if isinstance(value, str) else set(value)
        if self.insurance:
            if field == "metrics" and (
                unsupported_metric(evidence)
                or ambiguous_payment_count(evidence)
                or personal_payment(evidence)
            ):
                return False
            if field in ("group_by", "dimensions") and daily_grain(text):
                return False
        if self.supports_removal(field, evidence, value):
            return False
        requested, _, alternative, grouped_dimension = self._field_evidence(field, text)
        if alternative:
            return False
        if field in ("group_by", "dimensions") and month_axis and not grouped_dimension:
            normalized = normalize("NFKC", evidence)
            if any(
                not EXCLUSION.match(_compact(normalized[match.end() :]))
                for match in _MONTHLY.finditer(normalized)
            ):
                requested.add(month_axis)
        return values == requested

    def _field_evidence(self, field: InheritedField, text: str):
        mentions = self._mentions(field, text)
        requested = set()
        grouped_dimension = False
        excluded = set()
        alternative = False
        for key, _, end in mentions:
            tail = text[end:]
            grouped = _GROUP_SUFFIX.match(tail)
            displayed = _DISPLAY.match(tail)
            if field in ("group_by", "dimensions") and grouped:
                grouped_dimension = True
            if field == "time_dimension" and (grouped or displayed):
                continue
            if field == "group_by" and not grouped:
                continue
            if field == "dimensions" and not (grouped or displayed):
                continue
            modifier = grouped or displayed
            if field == "time_dimension":
                modifier = _BASIS.match(tail)
            elif field == "role":
                modifier = re.match("역할", tail)
            tail = tail[modifier.end() :] if modifier else tail
            if EXCLUSION.match(tail):
                excluded.add(key)
                continue
            if ALTERNATIVE.match(tail):
                alternative = True
            requested.add(key)

        return requested, excluded, alternative, grouped_dimension

    def disputed(self, field: InheritedField, value, evidence: str) -> bool:
        requested, excluded, alternative, _ = self._field_evidence(
            field, _compact(evidence)
        )
        values = {value} if isinstance(value, str) else set(value or [])
        if field == "metrics" and self.insurance and ambiguous_payment_count(evidence):
            return True
        if value and self.supports_removal(field, evidence, value):
            return True
        if alternative or (values & excluded and not values <= requested):
            return True
        # The investigation qualifier changes the population counted by claim_count.
        return (
            field == "metrics"
            and "investigated_claim_count" in requested
            and values != requested
        )

    def default_time_dimension(self, metrics: list[str]) -> str | None:
        if not metrics or not self.has_active_ids("metrics", metrics):
            return None
        defaults = {
            self._catalog.metrics[key].default_time_dimension for key in metrics
        }
        return defaults.pop() if len(defaults) == 1 else None

    def month_axis(self, metrics: list[str], basis: str | None = None) -> str | None:
        if basis in self._monthly_dimensions:
            return basis
        if not self.has_active_ids("metrics", metrics):
            return None
        defaults = {
            self._catalog.metrics[key].default_time_dimension for key in metrics
        }
        if len(defaults) == 1:
            default = defaults.pop()
            if default in self._monthly_dimensions:
                return default
        return None

    def has_reference(self, field: InheritedField, evidence: str) -> bool:
        text = _compact(evidence)
        references = self._mentions(field, text)
        if field == "role":
            return "역할" in text or bool(references)
        if field == "time_dimension":
            if references:
                return any(
                    not _GROUP_SUFFIX.match(text[end:])
                    and not _DISPLAY.match(text[end:])
                    for _, _, end in references
                )
            return bool(_BASIS.search(text)) and not _GROUP_CUE.search(text)
        if field == "group_by":
            if any(_GROUP_SUFFIX.match(text[end:]) for _, _, end in references):
                return True
            normalized = normalize("NFKC", evidence)
            return bool(_MONTHLY.search(normalized)) or bool(_GROUP_WORD.search(text))
        if field == "dimensions":
            return any(_DISPLAY.match(text[end:]) for _, _, end in references) or bool(
                _DISPLAY_WORD.search(text)
            )
        return bool(references)

    def display_clarify_option(self, option: str) -> str:
        """Convert exposed internal catalog/role IDs in a user-facing option to Korean labels."""
        raw = option.strip()
        if not raw:
            return option
        exact_labels: dict[str, str] = {}
        inline_labels: dict[str, str] = {}
        for metric_id, metric in self._catalog.metrics.items():
            exact_labels[metric_id] = metric.name
            inline_labels[metric_id] = metric.name
        for dim_id, dim in self._catalog.dimensions.items():
            exact_labels[dim_id] = f"{dim.name} 기준" if dim.type == "time" else dim.name
            inline_labels[dim_id] = dim.name
        for role_id, labels in _ROLES.items():
            exact_labels[role_id] = labels[0]
            inline_labels[role_id] = labels[0]

        if raw in exact_labels:
            return exact_labels[raw]

        converted = raw
        for key, label in sorted(inline_labels.items(), key=lambda kv: len(kv[0]), reverse=True):
            # Remove redundant parenthetical raw IDs like "사고발생월 (accident_month)"
            converted = re.sub(
                rf"\s*\(\s*{re.escape(key)}\s*\)",
                "",
                converted,
            )
            # Replace standalone bare ID tokens inside Korean option phrases
            converted = re.sub(
                rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])",
                label,
                converted,
            )
        return re.sub(r"\s{2,}", " ", converted).strip()

    def display_clarify_options(self, options: Sequence[str]) -> list[str]:
        """Format user-facing clarify_options with Korean catalog labels, preserving order."""
        formatted: list[str] = []
        for opt in options:
            label = self.display_clarify_option(opt)
            if label and label not in formatted:
                formatted.append(label)
        return formatted

    def mentions_unsupported_time_basis(self, evidence: str) -> bool:
        return bool(_UNSUPPORTED_TIME_BASIS.search(_compact(evidence)))

    def unambiguous_metric_selection(
        self, evidence: str, options: Sequence[str] = ()
    ) -> str | None:
        """Return a single unambiguous metric selection without parsing composite options."""
        if self.insurance and (
            unsupported_metric(evidence)
            or ambiguous_payment_count(evidence)
            or personal_payment(evidence)
        ):
            return None
        if self.supports_removal("metrics", evidence):
            return None
        requested, excluded, alternative, _ = self._field_evidence(
            "metrics", _compact(evidence)
        )
        if alternative or excluded or len(requested) != 1:
            return None
        metric = next(iter(requested))
        if not options:
            return metric
        matching_options: list[str] = []
        for option in options:
            opt_req, opt_excl, opt_alt, _ = self._field_evidence(
                "metrics", _compact(option)
            )
            if not opt_alt and not opt_excl and opt_req == {metric}:
                matching_options.append(option)
        if len(matching_options) != 1:
            return None
        chosen_option = matching_options[0]
        # Never arbitrarily unpack composite options containing extra slot qualifiers.
        if (
            explicit_period(chosen_option) is not None
            or self.has_reference("role", chosen_option)
            or self.has_reference("group_by", chosen_option)
            or self.has_reference("time_dimension", chosen_option)
        ):
            return None
        return metric

    def unambiguous_time_dimension(self, evidence: str) -> str | None:
        """Return a single explicit time_dimension mentioned in evidence (e.g. '지급월 기준')."""
        if self.insurance and daily_grain(evidence):
            return None
        if self.supports_removal("time_dimension", evidence):
            return None
        requested, excluded, alternative, _ = self._field_evidence(
            "time_dimension", _compact(evidence)
        )
        if alternative or len(requested) != 1:
            return None
        dim = next(iter(requested))
        if dim in excluded:
            return None
        return dim

    def supports_removal(
        self, field: InheritedField, evidence: str, known: str | list[str] | None = None
    ) -> bool:
        text = _compact(evidence)
        cues = _REMOVAL_CUES[field]
        if field in ("role", "time_dimension", "group_by"):
            named = self._mentions(field, text)
            suffix = {
                "role": r"(?:역할)?(?:조건|구분)?",
                "time_dimension": "기준",
                "group_by": r"별(?:집계|구분|표시)?",
            }[field]
            allowed = [known] if isinstance(known, str) else known
            removed = set()
            for key, _, end in named:
                modifier = re.match(suffix, text[end:])
                if modifier and _REMOVAL.match(text[end + modifier.end() :]):
                    removed.add(key)
            if removed:
                return allowed is None or removed == set(allowed)
        return any(_REMOVAL.match(text[cue.end() :]) for cue in cues.finditer(text))
