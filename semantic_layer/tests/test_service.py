import json
from unittest.mock import Mock

import pytest
import yaml
from pydantic import ValidationError

from semantic_layer import QueryIR, SemanticResult, resolve
from semantic_layer.demo import SAMPLE, mock_interpreter
from semantic_layer.models import Period
from semantic_layer.service import load_catalog


def test_catalog_and_request_are_passed():
    previous = QueryIR(subject=SAMPLE.target_id, metrics=["demo_count"])
    request = SAMPLE.model_copy(update={"previous_ir": previous})
    interpreter = Mock(side_effect=mock_interpreter)
    result = resolve(request, interpreter)
    prompt, payload = interpreter.call_args.args
    assert (
        yaml.safe_load(prompt.split("<CATALOG>")[1].split("</CATALOG>")[0])
        == load_catalog()
    )
    assert json.loads(payload) == request.model_dump()
    assert result.query_ir.metrics == ["demo_count"]


def test_prompt_grounds_query_ir_in_request():
    interpreter = Mock(side_effect=mock_interpreter)
    resolve(SAMPLE, interpreter)
    prompt, _ = interpreter.call_args.args
    instructions = " ".join(prompt.split("<CATALOG>", 1)[0].split())

    assert "subject에는 요청 JSON의 target_id를 그대로 복사한다." in instructions
    assert "역할 근거가 없으면 null을 반환한다." in instructions
    assert "요청한 항목이 없으면 []를 반환한다." in instructions
    assert "집계를 나눌 기준이 없으면 []를 반환한다." in instructions
    assert "조회 기간이 없으면 null을 반환한다." in instructions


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
    assert resolve(SAMPLE, Mock(return_value=result)) == result


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"metrics": ["unknown"]}, "ABSTAIN"),
        ({"subject": "other"}, "BLOCK"),
        ({"group_by": ["unknown"]}, "ABSTAIN"),
    ],
)
def test_invalid_ir(overrides, expected):
    fields = {"subject": SAMPLE.target_id, "metrics": ["demo_count"], **overrides}
    output = SemanticResult(status="RESOLVED", query_ir=QueryIR(**fields))
    assert resolve(SAMPLE, Mock(return_value=output)).status == expected


def test_inconsistent_status():
    with pytest.raises(ValidationError):
        SemanticResult(status="RESOLVED")


def test_unknown_rule():
    output = mock_interpreter("", SAMPLE.model_dump_json())
    output.applied_rules = ["undefined"]
    assert resolve(SAMPLE, Mock(return_value=output)).status == "ABSTAIN"


def test_previous_subject_checked_before_interpretation():
    request = SAMPLE.model_copy(update={"previous_ir": QueryIR(subject="other")})
    interpreter = Mock()
    assert resolve(request, interpreter).status == "BLOCK"
    interpreter.assert_not_called()


def test_reversed_period():
    with pytest.raises(ValidationError):
        Period(start="2025-02", end="2025-01", date_type="accident_month")


def test_local_catalog_preserves_nested_definitions(tmp_path):
    catalog = load_catalog()
    catalog["metrics"]["local_metric"] = {
        "label": "로컬 합성 지표",
        "mapping_candidates": [{"table": "example", "column": "example_id"}],
    }
    for name, entries in catalog.items():
        (tmp_path / f"{name}.yaml").write_text(
            yaml.safe_dump(entries), encoding="utf-8"
        )
    assert load_catalog(tmp_path) == catalog
    expected = SemanticResult(
        status="RESOLVED",
        query_ir=QueryIR(subject=SAMPLE.target_id, metrics=["local_metric"]),
    )
    assert (
        resolve(SAMPLE, Mock(return_value=expected), catalog_dir=tmp_path) == expected
    )
