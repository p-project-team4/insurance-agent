from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_serializer,
    model_validator,
)

CATALOG_SECTIONS = ("entities", "metrics", "dimensions", "rules")
CatalogId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DefinitionStatus = Literal["draft", "active", "deprecated"]
Comparison = Literal["eq", "ne", "lt", "lte", "gt", "gte"]
FilterOperator = Literal[Comparison, "in", "not_in", "between"]
TimeGrain = Literal["hour", "day", "month", "quarter", "year"]


def _unique_components(components: list[str]) -> list[str]:
    if len(set(components)) != len(components):
        raise ValueError("식별자 구성요소는 중복될 수 없습니다.")
    return components


Identity = Annotated[
    list[CatalogId], Field(min_length=1), AfterValidator(_unique_components)
]


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Definition(CatalogModel):
    id: CatalogId
    name: Text
    description: Text
    status: DefinitionStatus
    sources: list[Text] = Field(default_factory=list)


class CatalogItem(Definition):
    synonyms: list[Text] = Field(default_factory=list)
    rule_refs: list[CatalogId] = Field(default_factory=list)


class Grain(CatalogModel):
    description: Text
    identity: Identity


class Attribute(CatalogModel):
    type: Literal["string", "integer", "number", "boolean", "date", "month"]


class Relationship(CatalogModel):
    target_entity: CatalogId
    cardinality: (
        Literal["one_to_one", "one_to_many", "many_to_one", "many_to_many"] | None
    ) = None


class Entity(CatalogItem):
    grain: Grain
    attributes: dict[CatalogId, Attribute]
    relationships: list[Relationship] = Field(default_factory=list)


class AggregateCondition(CatalogModel):
    attribute: CatalogId
    operator: Comparison
    value: str | int | float | bool


class AggregateCalculation(CatalogModel):
    kind: Literal["aggregate"]
    conditions: list[AggregateCondition] = Field(default_factory=list)


class RowCount(AggregateCalculation):
    operation: Literal["count_rows"]


class AttributeAggregate(AggregateCalculation):
    operation: Literal["count", "count_distinct", "sum", "avg", "min", "max"]
    attribute: CatalogId | None = None
    attributes: Identity | None = None

    @model_validator(mode="after")
    def check_operands(self) -> Self:
        if {"attribute", "attributes"} <= self.model_fields_set or (
            self.attribute is None
        ) == (self.attributes is None):
            raise ValueError("attribute 또는 attributes 중 하나가 필요합니다.")
        if self.attributes is not None and self.operation != "count_distinct":
            raise ValueError("복합 attributes는 count_distinct만 지원합니다.")
        return self

    @model_serializer(mode="wrap")
    def serialize_operand(self, serializer):
        result = serializer(self)
        result.pop("attributes" if self.attributes is None else "attribute", None)
        return result


Aggregate = Annotated[RowCount | AttributeAggregate, Field(discriminator="operation")]


class Derived(CatalogModel):
    kind: Literal["derived"]
    operation: Literal["ratio"]
    numerator: CatalogId
    denominator: CatalogId
    on_zero_denominator: Literal["null", "zero", "error"]


class Metric(CatalogItem):
    entity: CatalogId
    calculation: Annotated[Aggregate | Derived, Field(discriminator="kind")]
    unit: Text
    default_time_dimension: CatalogId | None = None
    allowed_filters: list[CatalogId] = Field(default_factory=list)
    allowed_group_by: list[CatalogId] = Field(default_factory=list)
    null_policy: Literal["ignore", "zero", "propagate"]


class DimensionBase(CatalogItem):
    entity: CatalogId
    allowed_operators: list[FilterOperator] = Field(default_factory=list)
    groupable: bool


class TimeParams(CatalogModel):
    precision: TimeGrain
    aggregation_grains: Annotated[list[TimeGrain], Field(min_length=1)]


class TimeDimension(DimensionBase):
    type: Literal["time"]
    type_params: TimeParams


class Category(CatalogModel):
    name: Text
    synonyms: list[Text] = Field(default_factory=list)


class CategoricalParams(CatalogModel):
    values: Annotated[dict[CatalogId, Category], Field(min_length=1)]


class CategoricalDimension(DimensionBase):
    type: Literal["categorical"]
    type_params: CategoricalParams


class IdentifierParams(CatalogModel):
    components: Identity


class IdentifierDimension(DimensionBase):
    type: Literal["identifier"]
    type_params: IdentifierParams


Dimension = Annotated[
    TimeDimension | CategoricalDimension | IdentifierDimension,
    Field(discriminator="type"),
]


class RuleScope(CatalogModel):
    entities: list[CatalogId] = Field(default_factory=list)
    metrics: list[CatalogId] = Field(default_factory=list)
    dimensions: list[CatalogId] = Field(default_factory=list)


class RuleBase(Definition):
    scope: RuleScope


class SemanticParams(CatalogModel):
    instruction: Text


class SemanticRule(RuleBase):
    type: Literal["semantic"]
    stage: Literal["interpretation"]
    executor: Literal["llm"]
    params: SemanticParams


class DefaultParams(CatalogModel):
    # Phase 1 declarations specify a fixed time dimension.
    time_dimension: CatalogId | None = None
    handler: CatalogId = "default_time_dimension"

    @model_validator(mode="after")
    def check_fixed_dimension(self) -> Self:
        if self.time_dimension is not None and self.handler != "default_time_dimension":
            raise ValueError(
                "고정 시간 차원은 default_time_dimension에서만 지정할 수 있습니다."
            )
        return self


class DefaultRule(RuleBase):
    type: Literal["default"]
    stage: Literal["normalization"]
    executor: Literal["python"]
    params: DefaultParams


class ConstraintParams(CatalogModel):
    check: CatalogId


class ConstraintRule(RuleBase):
    type: Literal["constraint"]
    stage: Literal["validation"]
    executor: Literal["python"]
    params: ConstraintParams


Rule = Annotated[
    SemanticRule | DefaultRule | ConstraintRule, Field(discriminator="type")
]


def _reference[T](entries: Mapping[str, T], key: str, path: str) -> T:
    if key not in entries:
        raise ValueError(f"{path}: 존재하지 않는 ID '{key}'")
    return entries[key]


class LogicalCatalog(CatalogModel):
    @property
    def active_semantic_rule_ids(self) -> list[str]:
        return sorted(
            key
            for key, rule in self.rules.items()
            if rule.executor == "llm" and rule.status == "active"
        )

    entities: Annotated[dict[CatalogId, Entity], Field(min_length=1)]
    metrics: Annotated[dict[CatalogId, Metric], Field(min_length=1)]
    dimensions: Annotated[dict[CatalogId, Dimension], Field(min_length=1)]
    rules: Annotated[dict[CatalogId, Rule], Field(min_length=1)]

    @model_validator(mode="before")
    @classmethod
    def copy_keys_to_missing_ids(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        for section in CATALOG_SECTIONS:
            entries = data.get(section)
            if isinstance(entries, dict):
                normalized[section] = {
                    key: {"id": key, **entry} if isinstance(entry, dict) else entry
                    for key, entry in entries.items()
                }
        return normalized

    @model_validator(mode="after")
    def check_references(self) -> Self:
        for section in CATALOG_SECTIONS:
            for key, entry in getattr(self, section).items():
                if entry.id != key:
                    raise ValueError(
                        f"{section}.{key}.id: 사전 키와 ID '{entry.id}'가 다릅니다."
                    )
                if isinstance(entry, CatalogItem):
                    for rule_id in entry.rule_refs:
                        _reference(self.rules, rule_id, f"{section}.{key}.rule_refs")

        for key, entity in self.entities.items():
            for component in entity.grain.identity:
                _reference(
                    entity.attributes, component, f"entities.{key}.grain.identity"
                )
            for index, relationship in enumerate(entity.relationships):
                path = f"entities.{key}.relationships[{index}].target_entity"
                _reference(self.entities, relationship.target_entity, path)

        for key, dimension in self.dimensions.items():
            path = f"dimensions.{key}"
            entity = _reference(self.entities, dimension.entity, f"{path}.entity")
            if isinstance(dimension, IdentifierDimension):
                for component in dimension.type_params.components:
                    _reference(
                        entity.attributes, component, f"{path}.type_params.components"
                    )

        dependencies = {}
        for key, metric in self.metrics.items():
            dependencies[key] = self._check_metric(key, metric)
        try:
            TopologicalSorter(dependencies).prepare()
        except CycleError as error:
            cycle = " -> ".join(error.args[1])
            raise ValueError(f"metrics.calculation: 순환 참조 {cycle}") from None

        for key, rule in self.rules.items():
            for section in ("entities", "metrics", "dimensions"):
                for target in getattr(rule.scope, section):
                    _reference(
                        getattr(self, section), target, f"rules.{key}.scope.{section}"
                    )
            if isinstance(rule, DefaultRule) and rule.params.time_dimension is not None:
                self._check_time_dimension(
                    rule.params.time_dimension, f"rules.{key}.params.time_dimension"
                )
        return self

    def _check_metric(self, key: str, metric: Metric) -> tuple[str, ...]:
        path = f"metrics.{key}"
        entity = _reference(self.entities, metric.entity, f"{path}.entity")
        if metric.default_time_dimension is not None:
            self._check_time_dimension(
                metric.default_time_dimension, f"{path}.default_time_dimension"
            )
        for dimension_id in metric.allowed_filters:
            _reference(self.dimensions, dimension_id, f"{path}.allowed_filters")
        for dimension_id in metric.allowed_group_by:
            dimension = _reference(
                self.dimensions, dimension_id, f"{path}.allowed_group_by"
            )
            if not dimension.groupable:
                raise ValueError(
                    f"{path}.allowed_group_by: '{dimension_id}'은 그룹화할 수 없습니다."
                )

        calculation = metric.calculation
        if isinstance(calculation, Derived):
            _reference(
                self.metrics, calculation.numerator, f"{path}.calculation.numerator"
            )
            _reference(
                self.metrics, calculation.denominator, f"{path}.calculation.denominator"
            )
            return calculation.numerator, calculation.denominator

        if isinstance(calculation, AttributeAggregate):
            if calculation.attribute is not None:
                _reference(
                    entity.attributes,
                    calculation.attribute,
                    f"{path}.calculation.attribute",
                )
            for attribute in calculation.attributes or ():
                _reference(
                    entity.attributes, attribute, f"{path}.calculation.attributes"
                )
        for index, condition in enumerate(calculation.conditions):
            _reference(
                entity.attributes,
                condition.attribute,
                f"{path}.calculation.conditions[{index}].attribute",
            )
        return ()

    def _check_time_dimension(self, key: str, path: str) -> None:
        if not isinstance(_reference(self.dimensions, key, path), TimeDimension):
            raise ValueError(f"{path}: '{key}'은 Time Dimension이어야 합니다.")  # noqa: TRY004 (Pydantic validation)
