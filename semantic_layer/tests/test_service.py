import json
import subprocess
import sys
from unittest.mock import Mock

import pytest
import yaml
from pydantic import ValidationError

from semantic_layer import QueryIR, SemanticResult, resolve
from semantic_layer.demo import SAMPLE, mock_interpreter
from semantic_layer.intent import InterpretedIntent
from semantic_layer.models import Period
from semantic_layer.service import BUNDLED_CATALOG, load_catalog


def test_catalog_and_request_are_passed():
    previous = QueryIR(subject=SAMPLE.target_id, metrics=["demo_count"])
    request = SAMPLE.model_copy(update={"previous_ir": previous})
    interpreter = Mock(side_effect=mock_interpreter)
    result = resolve(request, interpreter, catalog_dir=BUNDLED_CATALOG)
    prompt, payload = interpreter.call_args.args
    expected_catalog = load_catalog().model_dump()
    for entries in expected_catalog.values():
        for entry in entries.values():
            del entry["sources"]
    assert (
        yaml.safe_load(prompt.split("<CATALOG>")[1].split("</CATALOG>")[0])
        == expected_catalog
    )
    assert json.loads(payload) == request.model_dump()
    assert result.query_ir.metrics == ["demo_count"]


@pytest.mark.parametrize(
    "status,extra",
    [
        ("CLARIFY", {"clarification": "어떤 기간인가요?"}),
        ("BLOCK", {"reason": "범위 밖"}),
        ("ABSTAIN", {"reason": "근거 부족"}),
    ],
)
def test_nonresolved(status, extra):
    result = SemanticResult(status=status, **extra)
    intent = InterpretedIntent(status=status, **extra)
    assert (
        resolve(SAMPLE, Mock(return_value=intent), catalog_dir=BUNDLED_CATALOG)
        == result
    )


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"metrics": ["unknown"]}, "RETRY"),
        ({"target_change": True}, "BLOCK"),
        ({"group_by": ["unknown"]}, "RETRY"),
    ],
)
def test_invalid_ir(overrides, expected):
    fields = {"metrics": ["demo_count"], **overrides}
    output = InterpretedIntent(status="RESOLVED", **fields)
    assert (
        resolve(SAMPLE, Mock(return_value=output), catalog_dir=BUNDLED_CATALOG).status
        == expected
    )


def test_inconsistent_status():
    with pytest.raises(ValidationError):
        SemanticResult(status="RESOLVED")


def test_unknown_rule():
    output = mock_interpreter("", SAMPLE.model_dump_json())
    output.applied_rules = ["undefined"]
    assert (
        resolve(SAMPLE, Mock(return_value=output), catalog_dir=BUNDLED_CATALOG).status
        == "RETRY"
    )


def test_previous_subject_checked_before_catalog_loading(tmp_path):
    request = SAMPLE.model_copy(update={"previous_ir": QueryIR(subject="other")})
    interpreter = Mock()
    assert resolve(request, interpreter, catalog_dir=tmp_path).status == "BLOCK"
    interpreter.assert_not_called()


def test_reversed_period():
    with pytest.raises(ValidationError):
        Period(start="2025-02", end="2025-01", date_type="accident_month")


def test_local_catalog_preserves_nested_definitions(tmp_path):
    catalog = load_catalog().model_dump()
    catalog["metrics"]["local_metric"] = dict(
        catalog["metrics"]["demo_count"],
        id="local_metric",
        name="로컬 합성 지표",
        rule_refs=["local_constraint"],
        calculation={
            "kind": "aggregate",
            "operation": "count_distinct",
            "attribute": "event_id",
            "conditions": [
                {"attribute": "event_id", "operator": "ne", "value": "synthetic"}
            ],
        },
    )
    catalog["rules"]["local_constraint"] = {
        "id": "local_constraint",
        "name": "로컬 합성 규칙",
        "description": "기간이 필요한 조회를 선언한다.",
        "status": "active",
        "sources": [],
        "type": "constraint",
        "stage": "validation",
        "executor": "python",
        "scope": {"entities": [], "metrics": ["local_metric"], "dimensions": []},
        "params": {"check": "period_required"},
    }
    for name, entries in catalog.items():
        (tmp_path / f"{name}.yaml").write_text(
            yaml.safe_dump(entries), encoding="utf-8"
        )
    assert load_catalog(tmp_path).model_dump() == catalog
    intent = InterpretedIntent(status="RESOLVED", metrics=["local_metric"])
    result = resolve(SAMPLE, Mock(return_value=intent), catalog_dir=tmp_path)
    assert (
        result.status == "CLARIFY"
    )  # active scoped period_required now runs in Python
    result = resolve(SAMPLE, mock_interpreter, catalog_dir=tmp_path)
    assert result.status == "RESOLVED"  # demo_count is outside that scope


def test_invalid_catalog_prevents_interpreter_call(tmp_path):
    for path in BUNDLED_CATALOG.glob("*.yaml"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    metrics_path = tmp_path / "metrics.yaml"
    contents = metrics_path.read_text(encoding="utf-8")
    metrics_path.write_text(
        contents.replace("entity: demo_event", "entity: missing_entity"),
        encoding="utf-8",
    )
    interpreter = Mock()

    with pytest.raises(
        ValidationError, match=r"metrics\.demo_count\.entity.*missing_entity"
    ):
        resolve(SAMPLE, interpreter, catalog_dir=tmp_path)

    interpreter.assert_not_called()


def test_mock_demo_runs_as_a_module():
    completed = subprocess.run(
        [sys.executable, "-B", "-m", "semantic_layer.demo"],
        capture_output=True,
        check=True,
        text=True,
    )
    result = SemanticResult.model_validate_json(completed.stdout)
    assert result.status == "RESOLVED"
    assert result.query_ir.subject == SAMPLE.target_id
    assert result.query_ir.metrics == ["demo_count"]
    assert result.applied_rules == ["demo_scope"]


def test_synthetic_explicit_period_keeps_shared_ir_date_type():
    intent = InterpretedIntent(
        status="RESOLVED",
        metrics=["demo_count"],
        time_expression={"kind": "month", "month": "2020-06"},
        time_dimension="accident_month",
    )
    result = resolve(SAMPLE, Mock(return_value=intent), catalog_dir=BUNDLED_CATALOG)
    assert result.query_ir.period == Period(
        start="2020-06", end="2020-06", date_type="accident_month"
    )
    assert result.default_rules == []


def test_unregistered_shared_period_id_in_custom_catalog_retries(tmp_path):
    for path in BUNDLED_CATALOG.glob("*.yaml"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    intent = InterpretedIntent(
        status="RESOLVED",
        metrics=["demo_count"],
        time_expression={"kind": "month", "month": "2020-06"},
        time_dimension="accident_month",
    )
    result = resolve(SAMPLE, Mock(return_value=intent), catalog_dir=tmp_path)
    assert result.status == "RETRY" and "accident_month" in result.reason
    assert result.query_ir is None
