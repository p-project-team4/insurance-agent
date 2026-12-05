from shutil import copytree

import pytest
import yaml
from pydantic import ValidationError
from yaml.constructor import ConstructorError

from semantic_layer.catalog_models import (
    AttributeAggregate,
    CategoricalDimension,
    ConstraintRule,
    DefaultRule,
    Derived,
    IdentifierDimension,
    LogicalCatalog,
    RowCount,
    SemanticRule,
    TimeDimension,
)
from semantic_layer.service import BUNDLED_CATALOG, build_prompt, load_catalog


@pytest.fixture
def catalog_data():
    return {
        path.stem: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in BUNDLED_CATALOG.glob("*.yaml")
    }


@pytest.fixture
def extended_data(catalog_data):
    entity = catalog_data["entities"]["demo_event"]
    entity["attributes"]["event_part"] = {"type": "integer"}
    entity["grain"]["identity"].append("event_part")
    entity["relationships"] = [{"target_entity": "demo_other"}]
    catalog_data["entities"]["demo_other"] = {
        **entity,
        "id": "demo_other",
        "relationships": [],
    }
    dimensions = catalog_data["dimensions"]
    shared = {
        "name": "합성 조회 항목",
        "description": "합성 데모 전용",
        "entity": "demo_event",
        "status": "draft",
        "allowed_operators": ["eq"],
    }
    dimensions["demo_identifier"] = {
        **shared,
        "type": "identifier",
        "groupable": False,
        "type_params": {"components": ["event_id", "event_part"]},
    }
    dimensions["demo_category"] = {
        **shared,
        "type": "categorical",
        "groupable": True,
        "type_params": {"values": {"sample": {"name": "예시", "synonyms": ["보기"]}}},
    }
    metrics = catalog_data["metrics"]
    metrics["demo_count"]["allowed_filters"] = ["demo_identifier"]
    metrics["demo_distinct"] = {
        **metrics["demo_count"],
        "id": "demo_distinct",
        "calculation": {
            "kind": "aggregate",
            "operation": "count_distinct",
            "attribute": "event_id",
            "conditions": [{"attribute": "event_part", "operator": "gte", "value": 0}],
        },
    }
    metrics["demo_ratio"] = {
        **metrics["demo_count"],
        "id": "demo_ratio",
        "unit": "비율",
        "calculation": {
            "kind": "derived",
            "operation": "ratio",
            "numerator": "demo_distinct",
            "denominator": "demo_count",
            "on_zero_denominator": "null",
        },
    }
    rules = catalog_data["rules"]
    rules["demo_default"] = {
        "name": "합성 시간 기본값",
        "description": "합성 규칙 선언",
        "type": "default",
        "scope": {"metrics": ["demo_count"]},
        "executor": "python",
        "stage": "normalization",
        "params": {"time_dimension": "demo_month"},
        "status": "draft",
    }
    rules["demo_constraint"] = {
        "name": "합성 제약",
        "description": "합성 규칙 선언",
        "type": "constraint",
        "scope": {"dimensions": ["demo_month"]},
        "executor": "python",
        "stage": "validation",
        "params": {"check": "period_required"},
        "status": "deprecated",
    }
    return catalog_data


def test_loads_typed_bundle():
    catalog = load_catalog()
    assert isinstance(catalog, LogicalCatalog)
    assert catalog.entities["demo_event"].grain.identity == ["event_id"]
    assert isinstance(catalog.metrics["demo_count"].calculation, RowCount)
    assert isinstance(catalog.dimensions["demo_month"], TimeDimension)
    assert isinstance(catalog.rules["demo_scope"], SemanticRule)


def test_extended_catalog_variants(extended_data):
    catalog = LogicalCatalog.model_validate(extended_data)
    assert catalog.entities["demo_event"].grain.identity == ["event_id", "event_part"]
    identifier = catalog.dimensions["demo_identifier"]
    assert isinstance(identifier, IdentifierDimension)
    assert identifier.id == "demo_identifier"
    assert identifier.type_params.components == ["event_id", "event_part"]
    category = catalog.dimensions["demo_category"]
    assert isinstance(category, CategoricalDimension)
    assert category.type_params.values["sample"].synonyms == ["보기"]
    aggregate = catalog.metrics["demo_distinct"].calculation
    assert isinstance(aggregate, AttributeAggregate)
    assert aggregate.conditions[0].attribute == "event_part"
    derived = catalog.metrics["demo_ratio"].calculation
    assert isinstance(derived, Derived)
    assert derived.on_zero_denominator == "null"
    assert isinstance(catalog.rules["demo_default"], DefaultRule)
    assert isinstance(catalog.rules["demo_constraint"], ConstraintRule)


def test_required_catalog_field(extended_data):
    del extended_data["metrics"]["demo_count"]["name"]
    with pytest.raises(ValidationError, match=r"metrics\.demo_count\.name"):
        LogicalCatalog.model_validate(extended_data)


@pytest.mark.parametrize(
    "path,value,error_path",
    [
        (
            ("dimensions", "demo_month", "groupable"),
            "true",
            "dimensions.demo_month.time.groupable",
        ),
        (
            ("metrics", "demo_count", "mapping_candidates"),
            [],
            "metrics.demo_count.mapping_candidates",
        ),
        (
            ("metrics", "demo_count", "calculation", "attribute"),
            "event_id",
            "count_rows.attribute",
        ),
        (("metrics", "demo_count", "id"), "another_id", "metrics.demo_count.id"),
        (("entities", "demo_event", "id"), "Bad-ID", "entities.demo_event.id"),
        (
            ("rules", "demo_default", "executor"),
            "llm",
            "rules.demo_default.default.executor",
        ),
        (
            ("metrics", "demo_count", "entity"),
            "missing_entity",
            "metrics.demo_count.entity",
        ),
        (
            ("metrics", "demo_distinct", "calculation", "attribute"),
            "missing_attr",
            "calculation.attribute",
        ),
        (
            ("dimensions", "demo_month", "entity"),
            "missing_entity",
            "dimensions.demo_month.entity",
        ),
        (
            ("entities", "demo_event", "relationships"),
            [{"target_entity": "missing_entity"}],
            "target_entity",
        ),
        (
            ("metrics", "demo_count", "allowed_filters"),
            ["missing_dimension"],
            "allowed_filters",
        ),
        (
            ("metrics", "demo_count", "allowed_group_by"),
            ["missing_dimension"],
            "allowed_group_by",
        ),
        (
            ("metrics", "demo_count", "rule_refs"),
            ["missing_rule"],
            "metrics.demo_count.rule_refs",
        ),
        (
            ("rules", "demo_scope", "scope"),
            {"entities": ["missing_entity"]},
            "rules.demo_scope.scope.entities",
        ),
        (
            ("rules", "demo_default", "scope"),
            {"metrics": ["missing_metric"]},
            "rules.demo_default.scope.metrics",
        ),
        (
            ("rules", "demo_constraint", "scope"),
            {"dimensions": ["missing_dim"]},
            "rules.demo_constraint.scope.dimensions",
        ),
        (
            ("metrics", "demo_count", "default_time_dimension"),
            "demo_category",
            "default_time_dimension",
        ),
        (
            ("rules", "demo_default", "params", "time_dimension"),
            "demo_category",
            "params.time_dimension",
        ),
        (
            ("metrics", "demo_ratio", "calculation", "numerator"),
            "missing_metric",
            "calculation.numerator",
        ),
    ],
)
def test_invalid_catalog_item(extended_data, path, value, error_path):
    target = extended_data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError) as caught:
        LogicalCatalog.model_validate(extended_data)
    assert error_path in str(caught.value)


def test_aggregate_condition_references_logical_attribute(extended_data):
    condition = extended_data["metrics"]["demo_distinct"]["calculation"]["conditions"][
        0
    ]
    condition["attribute"] = "missing_attr"
    with pytest.raises(
        ValidationError, match=r"conditions\[0\]\.attribute.*missing_attr"
    ):
        LogicalCatalog.model_validate(extended_data)


@pytest.mark.parametrize(
    "components", [[], ["event_id", "event_id"], ["event_id", "missing_attr"]]
)
@pytest.mark.parametrize("use_grain", [True, False])
def test_invalid_identity_components(extended_data, components, use_grain):
    if use_grain:
        extended_data["entities"]["demo_event"]["grain"]["identity"] = components
        error_field = "grain.identity"
    else:
        extended_data["dimensions"]["demo_identifier"]["type_params"]["components"] = (
            components
        )
        error_field = "type_params.components"
    with pytest.raises(ValidationError) as caught:
        LogicalCatalog.model_validate(extended_data)
    assert error_field in str(caught.value)


def test_derived_cycle(extended_data):
    metrics = extended_data["metrics"]
    metrics["demo_inverse"] = {
        **metrics["demo_ratio"],
        "id": "demo_inverse",
        "calculation": {
            **metrics["demo_ratio"]["calculation"],
            "numerator": "demo_ratio",
        },
    }
    metrics["demo_ratio"]["calculation"]["numerator"] = "demo_inverse"
    with pytest.raises(ValidationError, match="순환 참조") as caught:
        LogicalCatalog.model_validate(extended_data)
    assert "demo_ratio" in str(caught.value)
    assert "demo_inverse" in str(caught.value)


def test_allowed_filters_and_groups_are_independent(extended_data):
    catalog = LogicalCatalog.model_validate(extended_data)
    assert catalog.metrics["demo_count"].allowed_filters == ["demo_identifier"]
    assert catalog.metrics["demo_count"].allowed_group_by == ["demo_month"]

    extended_data["metrics"]["demo_count"]["allowed_group_by"].append("demo_identifier")
    with pytest.raises(ValidationError, match=r"allowed_group_by.*demo_identifier"):
        LogicalCatalog.model_validate(extended_data)


@pytest.mark.parametrize("nested", [False, True])
def test_duplicate_yaml_keys(tmp_path, nested):
    directory = copytree(BUNDLED_CATALOG, tmp_path / "catalog")
    path = directory / "entities.yaml"
    original = path.read_text(encoding="utf-8")
    if nested:
        key = "    event_id:\n      type: string\n"
        assert key in original
        updated = original.replace(key, key * 2)
        duplicate = "event_id"
    else:
        updated = original * 2
        duplicate = "demo_event"
    path.write_text(updated, encoding="utf-8")
    with pytest.raises(
        ConstructorError, match=f"duplicate key '{duplicate}'"
    ) as caught:
        load_catalog(directory)
    assert caught.value.problem_mark.name.endswith("entities.yaml")


def test_prompt_is_deterministic_across_key_order_and_excludes_sources(extended_data):
    extended_data["metrics"]["demo_count"]["sources"] = ["합성 자료 참고 문서"]
    first = LogicalCatalog.model_validate(extended_data)
    reordered = {
        section: dict(reversed(list(entries.items())))
        for section, entries in reversed(list(extended_data.items()))
    }
    reordered["metrics"]["demo_count"] = dict(
        reversed(list(reordered["metrics"]["demo_count"].items()))
    )
    second = LogicalCatalog.model_validate(reordered)

    prompt = build_prompt(first)
    assert prompt == build_prompt(first) == build_prompt(second)
    assert "합성 자료 참고 문서" not in prompt


@pytest.fixture
def insurance_catalog_dir():
    return BUNDLED_CATALOG.with_name("insurance_catalog")


def test_insurance_grains_population_and_metrics(insurance_catalog_dir):
    catalog = load_catalog(insurance_catalog_dir)
    accident = catalog.entities["accident"]
    claim = catalog.entities["claim"]
    assert accident.grain.identity == ["accident_id"]
    assert "accident_month" not in accident.attributes
    assert claim.grain.identity == ["accident_id", "claim_id"]
    assert [(r.target_entity, r.cardinality) for r in claim.relationships] == [
        ("payment_review", "one_to_many"),
        ("payment_detail", "one_to_many"),
    ]
    assert catalog.metrics["accident_count"].calculation.attribute == "accident_id"
    assert catalog.metrics["claim_count"].calculation.attributes == claim.grain.identity
    investigated = catalog.metrics["investigated_claim_count"]
    assert investigated.entity == "payment_review"
    assert investigated.calculation.attributes == claim.grain.identity
    assert [c.model_dump() for c in investigated.calculation.conditions] == [
        {"attribute": "investigation_flag", "operator": "eq", "value": True}
    ]
    paid = catalog.metrics["paid_amount_sum"]
    assert (paid.entity, paid.calculation.attribute, paid.unit) == (
        "payment_detail",
        "paid_amount",
        "천원",
    )
    for metric in catalog.metrics.values():
        payment = metric.entity.startswith("payment_")
        assert metric.default_time_dimension == (
            "payment_month" if payment else "accident_month"
        )
        assert metric.allowed_filters == (
            ["accident_month", "payment_month"] if payment else ["accident_month"]
        )
        assert metric.allowed_group_by == metric.allowed_filters


@pytest.mark.parametrize(
    "calculation",
    [
        {
            "operation": "count_distinct",
            "attribute": "event_id",
            "attributes": ["event_id"],
        },
        {"operation": "count_distinct", "attributes": []},
        {"operation": "count_distinct", "attributes": ["event_id", "event_id"]},
        {"operation": "count_distinct", "attributes": ["event_id", "missing"]},
        {"operation": "sum", "attributes": ["event_id", "event_part"]},
        {"operation": "count_distinct"},
    ],
)
def test_invalid_composite_aggregate(extended_data, calculation):
    extended_data["metrics"]["demo_count"]["calculation"] = {
        "kind": "aggregate",
        **calculation,
    }
    with pytest.raises(ValidationError):
        LogicalCatalog.model_validate(extended_data)


def test_invalid_cardinality(extended_data):
    extended_data["entities"]["demo_event"]["relationships"][0]["cardinality"] = (
        "none_to_many"
    )
    with pytest.raises(ValidationError, match="cardinality"):
        LogicalCatalog.model_validate(extended_data)


@pytest.mark.parametrize(
    "rule,parameter", [("demo_default", "handler"), ("demo_constraint", "check")]
)
def test_unknown_python_rule_declaration(extended_data, rule, parameter, tmp_path):
    extended_data["rules"][rule]["params"] = {parameter: "unknown_handler"}
    for section, entries in extended_data.items():
        (tmp_path / f"{section}.yaml").write_text(
            yaml.safe_dump(entries), encoding="utf-8"
        )
    with pytest.raises(ValueError, match="unknown_handler"):
        load_catalog(tmp_path)
