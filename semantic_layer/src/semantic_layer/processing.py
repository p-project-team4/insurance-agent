"""의미 해석 결과에 활성 카탈로그 규칙을 적용해 공용 IR을 생성한다."""

from dataclasses import dataclass, field
from datetime import date

from insurance_common import Period, QueryIR

from .catalog_models import ConstraintRule, DefaultRule, LogicalCatalog, RuleBase
from .intent import InterpretedIntent, TimeExpression, resolve_period_bounds
from .models import SemanticRequest, SemanticResult


@dataclass
class Normalization:
    request: SemanticRequest
    catalog: LogicalCatalog
    ir: QueryIR
    expression: TimeExpression | None
    dimension: str | None
    today: date
    bounds: tuple[str, str] | None = None
    basis: str | None = None
    defaults: list[str] = field(default_factory=list)
    empty_data_range: bool = False


def applies(rule: RuleBase, state: Normalization) -> bool:
    scope = rule.scope
    ir = state.ir
    entities = {
        state.catalog.metrics[m].entity
        for m in ir.metrics
        if m in state.catalog.metrics
    }
    dims = {*ir.dimensions, *ir.group_by, state.dimension}
    return (
        rule.status == "active"
        and (not scope.entities or bool(entities.intersection(scope.entities)))
        and (not scope.metrics or bool(set(ir.metrics).intersection(scope.metrics)))
        and (not scope.dimensions or bool(dims.intersection(scope.dimensions)))
    )


def default_time_dimension(state: Normalization, rule: DefaultRule) -> None:
    if state.dimension is not None or state.expression is None:
        return
    candidates = {
        state.catalog.metrics[m].default_time_dimension
        for m in state.ir.metrics
        if m in state.catalog.metrics
    }
    dimension = rule.params.time_dimension
    if dimension is None and len(candidates) == 1:
        dimension = candidates.pop()
    if dimension is not None:
        state.dimension = dimension
        state.defaults.append(rule.id)


def _source_data_bounds(
    state: Normalization,
) -> tuple[str | None, str | None, bool]:
    """Return authoritative (start_month, reference_month, source_empty) for this query."""
    ranges = state.request.data_ranges
    if ranges is None:
        return (state.request.data_start_month, state.request.data_reference_month, False)
    if not ranges:
        return (None, None, True)
    matched: list[tuple[str, str] | None] = []
    if state.dimension:
        for metric in state.ir.metrics:
            key = f"{metric}:{state.dimension}"
            if key in ranges:
                matched.append(ranges[key])
        if not matched and state.dimension in ranges:
            matched.append(ranges[state.dimension])
    if matched:
        if any(span is None for span in matched):
            return (None, None, True)
        starts = [span[0] for span in matched if span is not None]
        ends = [span[1] for span in matched if span is not None]
        return (min(starts), max(ends), False)
    return (state.request.data_start_month, state.request.data_reference_month, False)


def relative_time_reference(state: Normalization, rule: DefaultRule) -> None:
    expr = state.expression
    if expr is None or state.bounds is not None:
        return
    start_m, ref_m, source_empty = _source_data_bounds(state)
    if expr.kind == "recent_months":
        if source_empty or not ref_m:
            state.empty_data_range = True
            return
        state.bounds = resolve_period_bounds(
            expr,
            data_reference_month=ref_m,
            today=state.today,
            data_start_month=start_m,
        )
        state.basis = f"data_reference_month={ref_m}"
    elif expr.kind in ("this_month", "this_year", "last_year"):
        state.bounds = resolve_period_bounds(
            expr,
            data_reference_month=ref_m or state.request.data_reference_month,
            today=state.today,
            data_start_month=start_m,
        )
        state.basis = f"current_date={state.today.isoformat()}"
    elif expr.kind == "all_available":
        if source_empty:
            state.empty_data_range = True
            return
        if not start_m or not ref_m:
            return
        state.bounds = resolve_period_bounds(
            expr,
            data_reference_month=ref_m,
            today=state.today,
            data_start_month=start_m,
        )
        state.basis = f"available_range={start_m}..{ref_m}"
    else:
        return
    state.defaults.append(rule.id)


def subject_matches_target(state: Normalization) -> SemanticResult | None:
    if state.ir.subject != state.request.target_id:
        return SemanticResult(status="BLOCK", reason="조사 대상이 일치하지 않습니다.")


def period_required(state: Normalization) -> SemanticResult | None:
    if state.ir.period is None:
        return SemanticResult(status="CLARIFY", clarification="어느 기간을 조회할까요?")


def supported_catalog_ids(state: Normalization) -> SemanticResult | None:
    groups = set(state.ir.group_by + state.ir.dimensions)
    if state.dimension in state.catalog.dimensions:
        groups.add(state.dimension)
    for ids, definitions, label in (
        (state.ir.metrics, state.catalog.metrics, "지표"),
        (groups, state.catalog.dimensions, "차원"),
    ):
        if missing := sorted(set(ids) - definitions.keys()):
            return SemanticResult(
                status="RETRY",
                reason=f"카탈로그에 없는 {label}입니다: {missing}. "
                "원래 조건이 미지원이면 보류하세요.",
                attempted_ir=state.ir,
            )
        if any(definitions[key].status != "active" for key in ids):
            return SemanticResult(
                status="ABSTAIN", reason=f"비활성 {label}가 포함되어 있습니다."
            )


def metric_combination_compatibility(state: Normalization) -> SemanticResult | None:
    metrics = set(state.ir.metrics)
    if not metrics:
        return SemanticResult(
            status="ABSTAIN", reason="상세 목록 조회는 지원하지 않습니다."
        )
    if not metrics <= {
        "accident_count",
        "claim_count",
        "investigated_claim_count",
        "paid_amount_sum",
    }:
        return SemanticResult(
            status="ABSTAIN", reason="현재 실행기가 지원하지 않는 지표입니다."
        )
    if len(metrics) > 1 and metrics != {"accident_count", "claim_count"}:
        return SemanticResult(
            status="ABSTAIN", reason="함께 조회할 수 없는 지표 조합입니다."
        )


def metric_dimension_compatibility(state: Normalization) -> SemanticResult | None:
    groups = set(state.ir.dimensions + state.ir.group_by)
    for key in state.ir.metrics:
        metric = state.catalog.metrics[key]
        if state.dimension and state.dimension not in metric.allowed_filters:
            return SemanticResult(
                status="CLARIFY",
                clarification=f"{metric.name}에 지정한 기간 기준을 "
                "사용할 수 없습니다. 다른 기준으로 조회할까요?",
            )
        if not groups.issubset(metric.allowed_group_by):
            return SemanticResult(
                status="ABSTAIN",
                reason=f"{metric.name}에 지원하지 않는 그룹 기준입니다.",
            )


DEFAULT_HANDLERS = {
    "default_time_dimension": default_time_dimension,
    "relative_time_reference": relative_time_reference,
}
CONSTRAINT_HANDLERS = {
    "subject_matches_target": subject_matches_target,
    "supported_catalog_ids": supported_catalog_ids,
    "metric_combination_compatibility": metric_combination_compatibility,
    "metric_dimension_compatibility": metric_dimension_compatibility,
    "period_required": period_required,
}


def validate_handlers(catalog: LogicalCatalog, insurance: bool) -> None:
    required = set(DEFAULT_HANDLERS) | set(CONSTRAINT_HANDLERS) if insurance else set()
    for rule in catalog.rules.values():
        if isinstance(rule, DefaultRule):
            handler, registry = rule.params.handler, DEFAULT_HANDLERS
        elif isinstance(rule, ConstraintRule):
            handler, registry = rule.params.check, CONSTRAINT_HANDLERS
        else:
            continue
        if handler not in registry:
            raise ValueError(f"등록되지 않은 Python handler: {rule.id} ({handler})")
        if rule.status == "active" and not any(rule.scope.model_dump().values()):
            required.discard(handler)
    if required:
        raise ValueError(f"보험 업무 필수 전역 규칙 누락: {sorted(required)}")


def normalize(
    request: SemanticRequest,
    intent: InterpretedIntent,
    catalog: LogicalCatalog,
    today: date,
    *,
    legacy_demo_period: bool = False,
    inherited_period: bool = False,
) -> SemanticResult:
    expr = intent.time_expression
    fields = {
        key: getattr(intent, key)
        for key in ("metrics", "role", "dimensions", "group_by")
    }
    ir = QueryIR(subject=request.target_id, **fields)
    dimension = intent.time_dimension
    state = Normalization(request, catalog, ir, expr, dimension, today)
    if expr is not None and expr.kind in ("range", "year", "month"):
        try:
            state.bounds = resolve_period_bounds(
                expr,
                data_reference_month=request.data_reference_month,
                today=today,
                data_start_month=request.data_start_month,
            )
        except ValueError:
            return SemanticResult(
                status="RETRY",
                reason="기간의 시작월·종료월 또는 상대 기간 길이를 다시 해석해 주세요.",
            )
        if state.bounds:
            state.basis = "previous_ir" if inherited_period else "explicit"

    defaults = [r for r in catalog.rules.values() if isinstance(r, DefaultRule)]
    try:
        for rule in defaults:
            if applies(rule, state):
                DEFAULT_HANDLERS[rule.params.handler](state, rule)
        invalid_dimension = state.dimension not in (
            None,
            "accident_month",
            "payment_month",
            "contract_start_month",
        )
        if state.bounds and state.dimension and not invalid_dimension:
            ir.period = Period(
                start=state.bounds[0], end=state.bounds[1], date_type=state.dimension
            )
    except ValueError:
        return SemanticResult(
            status="RETRY",
            reason="기간의 시작월·종료월 또는 상대 기간 길이를 다시 해석해 주세요.",
        )

    if state.empty_data_range:
        return SemanticResult(
            status="ABSTAIN",
            reason="요청한 기간에 해당하는 데이터가 없어 답을 확정할 수 없습니다.",
        )

    checked = []
    constraints = [
        r
        for r in catalog.rules.values()
        if isinstance(r, ConstraintRule) and applies(r, state)
    ]
    # Check catalog IDs for every bundle. Check period compatibility after the metric combination.
    for handler, check in CONSTRAINT_HANDLERS.items():
        if handler == "metric_dimension_compatibility" and state.dimension is not None:
            missing_dimension = state.dimension not in catalog.dimensions
            # Keep the bundled demo's shared IR date types and recognize known unsupported bases.
            if missing_dimension and not (legacy_demo_period and not invalid_dimension):
                if state.dimension not in (
                    "claim_report_month",
                    "contract_start_month",
                ):
                    return SemanticResult(
                        status="RETRY",
                        reason=f"카탈로그에 없는 기간 기준입니다: {state.dimension!r}. "
                        "원래 조건이 미지원이면 명확화하거나 보류하세요.",
                        attempted_ir=ir,
                    )
                invalid_dimension = True
            if invalid_dimension:
                return SemanticResult(
                    status="CLARIFY",
                    clarification="지정한 기간 기준을 사용할 수 없습니다. 다른 기준으로 조회할까요?",
                )
        ids = [r.id for r in constraints if r.params.check == handler]
        if ids or handler == "supported_catalog_ids":
            if failure := check(state):
                return failure
            checked.extend(ids)
    if expr and ir.period is None:
        if expr.kind == "all_available" and not request.data_start_month:
            return SemanticResult(
                status="CLARIFY", clarification="어느 기간을 조회할까요?"
            )
        return SemanticResult(
            status="CLARIFY", clarification="기간을 적용할 시간 기준을 지정해 주세요."
        )
    if not (ir.metrics or ir.dimensions):
        return SemanticResult(
            status="ABSTAIN", reason="조회할 지표 또는 항목이 필요합니다."
        )
    return SemanticResult(
        status="RESOLVED",
        query_ir=ir,
        time_basis=state.basis,
        semantic_rules=intent.applied_rules,
        default_rules=state.defaults,
        constraint_rules=checked,
        applied_rules=list(
            dict.fromkeys(intent.applied_rules + state.defaults + checked)
        ),
    )
