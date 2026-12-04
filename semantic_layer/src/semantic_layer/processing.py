"""의미 해석 결과에 활성 카탈로그 규칙을 적용해 공용 IR을 생성한다."""

from dataclasses import dataclass, field
from datetime import date

from insurance_common import Period, QueryIR

from .catalog_models import ConstraintRule, DefaultRule, LogicalCatalog, RuleBase
from .intent import InterpretedIntent, TimeExpression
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


def relative_time_reference(state: Normalization, rule: DefaultRule) -> None:
    expr = state.expression
    if expr is None or state.bounds is not None:
        return
    if expr.kind == "recent_months":
        end = state.request.data_reference_month
        year, month = map(int, end.split("-"))
        start_year, start_month = divmod(year * 12 + month - expr.value, 12)
        if start_year < 1:
            raise ValueError("표현 가능한 기간을 초과했습니다.")
        state.bounds = (f"{start_year:04}-{start_month + 1:02}", end)
        state.basis = f"data_reference_month={end}"
    elif expr.kind in ("this_month", "this_year", "last_year"):
        year = state.today.year - (expr.kind == "last_year")
        month = state.today.isoformat()[:7]
        state.bounds = (
            (month, month)
            if expr.kind == "this_month"
            else (f"{year:04}-01", f"{year:04}-12")
        )
        state.basis = f"current_date={state.today.isoformat()}"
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
) -> SemanticResult:
    previous = request.previous_ir
    expr = intent.time_expression
    inherited_period = expr is not None and expr.kind == "inherit"
    if (intent.inherit and previous is None) or (
        (inherited_period or "time_dimension" in intent.inherit)
        and not (previous and previous.period)
    ):
        return SemanticResult(
            status="CLARIFY",
            clarification="이어받을 조건이 없습니다. 조회 조건을 지정해 주세요.",
        )
    fields = {
        key: getattr(previous if key in intent.inherit else intent, key)
        for key in ("metrics", "role", "dimensions", "group_by")
    }
    ir = QueryIR(subject=request.target_id, **fields)
    dimension = (
        previous.period.date_type
        if "time_dimension" in intent.inherit
        else intent.time_dimension
    )
    state = Normalization(request, catalog, ir, expr, dimension, today)
    if inherited_period:
        state.bounds = (previous.period.start, previous.period.end)
        state.basis = "previous_ir"
    elif expr is not None:
        if expr.kind == "range":
            state.bounds = (expr.start, expr.end)
        elif expr.kind == "year":
            state.bounds = (f"{expr.year:04}-01", f"{expr.year:04}-12")
        elif expr.kind == "month":
            state.bounds = (expr.month, expr.month)
        if state.bounds:
            state.basis = "explicit"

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
