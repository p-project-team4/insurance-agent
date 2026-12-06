import json
from shutil import copytree
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from semantic_layer import QueryIR, SemanticRequest, resolve
from semantic_layer.claude import _ClaudeIntent, claude_interpreter
from semantic_layer.demo import SAMPLE, mock_interpreter
from semantic_layer.intent import InterpretedIntent
from semantic_layer.prompt import build_prompt
from semantic_layer.service import (
    BUNDLED_CATALOG,
    INSURANCE_CATALOG,
    CatalogPrompt,
    load_catalog,
)


@pytest.fixture
def claude_sdk():
    pytest.importorskip("anthropic")


INSURANCE_SAMPLE = SemanticRequest(
    question="최근 6개월 동안 관련 청구에 기록된 보험금 지급액 합계는?",
    target_id="10001",
    data_reference_month="2020-06",
)


def wire_json(**intent):
    values = InterpretedIntent(**intent).model_dump()
    period = values.pop("time_expression") or {}
    return json.dumps(
        {
            **{key: "" if value is None else value for key, value in values.items()},
            "time_expression": dict(
                {
                    "kind": "",
                    "start": "",
                    "end": "",
                    "month": "",
                    "year": 0,
                    "value": 0,
                },
                **period,
            ),
        }
    )


@pytest.mark.parametrize(
    "catalog,request_data,intent",
    [
        (BUNDLED_CATALOG, SAMPLE, mock_interpreter("", "{}")),
        (
            INSURANCE_CATALOG,
            INSURANCE_SAMPLE,
            InterpretedIntent(
                status="RESOLVED",
                metrics=["paid_amount_sum"],
                time_expression={"kind": "recent_months", "value": 6},
            ),
        ),
    ],
)
@pytest.mark.usefixtures("claude_sdk")
def test_structured_call(catalog, request_data, intent):
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text=wire_json(**intent.model_dump()))],
    )
    result = resolve(
        request_data,
        claude_interpreter("test-model", mock_data_only=True, client=client),
        catalog_dir=catalog,
    )
    assert result.query_ir.metrics == intent.metrics
    args = client.messages.create.call_args.kwargs
    assert args["model"] == "test-model"
    assert args["output_config"]["format"]["type"] == "json_schema"
    items = args["output_config"]["format"]["schema"]["properties"]["applied_rules"][
        "items"
    ]
    expected_ids = sorted(
        key
        for key, rule in load_catalog(catalog).rules.items()
        if rule.type == "semantic" and rule.status == "active"
    )
    assert items == {"type": "string", "enum": expected_ids}
    assert {"period_required", "default_time_dimension"}.isdisjoint(items["enum"])
    assert json.dumps(expected_ids) in args["system"]
    assert type(args["system"]) is str
    assert "<CATALOG>" in args["system"]
    payload = json.loads(args["messages"][0]["content"])
    assert args["messages"][0]["role"] == "user"
    assert payload == request_data.model_dump(exclude={"target_id"})


@pytest.mark.parametrize("stop", ["end_turn", "refusal", "max_tokens"])
@pytest.mark.usefixtures("claude_sdk")
def test_incomplete_result(stop):
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(stop_reason=stop, content=[])
    result = resolve(
        SAMPLE,
        claude_interpreter("test-model", mock_data_only=True, client=client),
        catalog_dir=BUNDLED_CATALOG,
    )
    assert result.status == "ABSTAIN"


@pytest.mark.usefixtures("claude_sdk")
def test_unbundled_prompt_never_sent():
    client = Mock()
    with pytest.raises(ValueError):
        claude_interpreter("test-model", mock_data_only=True, client=client)(
            "local-only catalog", "{}"
        )
    client.messages.create.assert_not_called()


@pytest.mark.usefixtures("claude_sdk")
def test_identical_catalog_copy_never_sent(tmp_path):
    catalog_dir = copytree(BUNDLED_CATALOG, tmp_path / "catalog")
    assert build_prompt(load_catalog(catalog_dir)) == build_prompt(load_catalog())
    client = Mock()
    interpreter = claude_interpreter("test-model", mock_data_only=True, client=client)
    with pytest.raises(ValueError, match="승인된 번들 카탈로그만"):
        resolve(SAMPLE, interpreter, catalog_dir=catalog_dir)
    client.messages.create.assert_not_called()


@pytest.mark.usefixtures("claude_sdk")
def test_modified_bundled_prompt_never_sent():
    client = Mock()
    interpret = claude_interpreter("test-model", mock_data_only=True, client=client)
    prompt = CatalogPrompt(build_prompt(load_catalog()) + "modified", BUNDLED_CATALOG)
    with pytest.raises(ValueError, match="승인된 번들 카탈로그만"):
        interpret(prompt, SAMPLE.model_dump_json())
    client.messages.create.assert_not_called()


@pytest.mark.parametrize("link_directory", [False, True])
@pytest.mark.parametrize("catalog_name", ["BUNDLED_CATALOG", "INSURANCE_CATALOG"])
def test_symlinked_bundle_never_sent(
    tmp_path, monkeypatch, link_directory, catalog_name
):
    external = copytree(BUNDLED_CATALOG, tmp_path / "external")
    bundled = tmp_path.resolve() / "bundled"
    if link_directory:
        bundled.symlink_to(external, target_is_directory=True)
    else:
        copytree(BUNDLED_CATALOG, bundled)
        (bundled / "rules.yaml").unlink()
        (bundled / "rules.yaml").symlink_to(external / "rules.yaml")
    monkeypatch.setattr("semantic_layer.claude." + catalog_name, bundled)
    monkeypatch.setattr("semantic_layer.service." + catalog_name, bundled)
    client = Mock()
    with pytest.raises(ValueError, match="심볼릭 링크"):
        claude_interpreter("test-model", mock_data_only=True, client=client)
    client.messages.create.assert_not_called()


def test_external_calls_require_configured_mock_environment():
    client = Mock()
    with pytest.raises(ValueError, match="모의 데이터 전용"):
        claude_interpreter("test", client=client)
    client.messages.create.assert_not_called()


@pytest.mark.parametrize("field", ["question", "feedback", "attempted_ir"])
@pytest.mark.usefixtures("claude_sdk")
def test_personal_contact_values_never_sent(field):
    client = Mock()
    value = "fixture@example.invalid"
    updates = {
        "question": value,
        "feedback": [value],
        "attempted_ir": QueryIR(subject=SAMPLE.target_id, metrics=[value]),
    }
    result = resolve(
        SAMPLE.model_copy(update={field: updates[field]}),
        claude_interpreter("test", mock_data_only=True, client=client),
        catalog_dir=BUNDLED_CATALOG,
    )
    assert result.status == "BLOCK"
    client.messages.create.assert_not_called()


@pytest.mark.usefixtures("claude_sdk")
def test_dynamic_follow_up_and_retry_pass_only_logical_context():
    previous = QueryIR(subject=INSURANCE_SAMPLE.target_id, metrics=["accident_count"])
    attempted = QueryIR(subject=INSURANCE_SAMPLE.target_id, metrics=["claim_count"])
    fixture = INSURANCE_SAMPLE.model_copy(
        update={
            "question": "그때와 같은 기간의 청구는 몇 건이지?",
            "previous_ir": previous,
            "attempted_ir": attempted,
            "feedback": ["모의 수정 근거"],
        }
    )
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(
                type="text", text=wire_json(status="ABSTAIN", reason="모의 중단")
            )
        ],
    )
    interpreter = claude_interpreter("test", mock_data_only=True, client=client)
    resolve(fixture, interpreter)
    args = client.messages.create.call_args.kwargs
    assert "모의 수정 근거" not in args["system"]
    payload = json.loads(args["messages"][0]["content"])
    assert payload["previous_ir"] != payload["attempted_ir"]
    assert payload["feedback"] == fixture.feedback
    assert "target_id" not in payload
    assert (
        "subject" not in payload["previous_ir"]
        and "subject" not in payload["attempted_ir"]
    )
    fixture.feedback.append("사고월 기준으로 다시 해석")
    resolve(fixture, interpreter)
    assert client.messages.create.call_count == 2
    latest = json.loads(
        client.messages.create.call_args.kwargs["messages"][0]["content"]
    )
    assert latest["feedback"] == fixture.feedback


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "CLARIFY", "reason": "이유"},
        {"status": "RESOLVED", "clarification": "어느 쪽인가요?"},
        {"status": "BLOCK", "reason": " "},
        {"status": "ABSTAIN", "reason": "미지원", "metrics": ["paid_amount_sum"]},
        {"status": "RESOLVED", "metrics": ["accident_count"], "inherit": ["metrics"]},
        {"status": "RESOLVED", "time_expression": {"kind": "this_year", "value": 1}},
        {
            "status": "RESOLVED",
            "time_expression": {"kind": "recent_months", "value": 0},
        },
    ],
)
def test_invalid_structured_outputs(fields):
    with pytest.raises(ValidationError):
        InterpretedIntent.model_validate(fields)


def test_business_examples_conform_to_actual_output_schema():
    prompt = build_prompt(load_catalog(INSURANCE_CATALOG))
    examples = prompt.split("Few-shot Examples\n")[1].splitlines()
    assert 5 <= len(examples) <= 8
    statuses = {
        InterpretedIntent.model_validate(json.loads(line)["output"]).status
        for line in examples
    }
    assert statuses == {"RESOLVED", "CLARIFY", "ABSTAIN", "BLOCK"}


@pytest.mark.parametrize("remove_grouping", [False, True])
def test_follow_up_examples_keep_or_remove_grouping_as_requested(remove_grouping):
    prompt = build_prompt(load_catalog(INSURANCE_CATALOG))
    examples = [
        json.loads(line) for line in prompt.split("Few-shot Examples\n")[1].splitlines()
    ]
    phrase = "월별 구분 없이" if remove_grouping else "피해자 역할만"
    example = next(item for item in examples if phrase in item["question"])
    previous = QueryIR(
        subject=INSURANCE_SAMPLE.target_id,
        metrics=["paid_amount_sum"],
        role="insured",
        dimensions=["payment_month"],
        group_by=["accident_month"],
        period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
    )
    request = INSURANCE_SAMPLE.model_copy(
        update={"question": example["question"], "previous_ir": previous}
    )
    result = resolve(request, lambda *_: example["output"])
    expected = previous.model_copy(
        update={"group_by": [], "dimensions": []}
        if remove_grouping
        else {"role": "victim"}
    )
    assert result.query_ir == expected


def test_same_question_with_different_selected_target(claude_sdk):
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(
                type="text",
                text=wire_json(
                    status="RESOLVED",
                    metrics=["claim_count"],
                    time_expression={"kind": "year", "year": 2019},
                ),
            )
        ],
    )
    question = "102번 대상자의 2019년 청구는 몇 건이야?"
    interpret = claude_interpreter("test", mock_data_only=True, client=client)
    blocked = resolve(SemanticRequest(question=question, target_id="101"), interpret)
    assert blocked.status == "BLOCK"
    client.messages.create.assert_not_called()

    resolved = resolve(SemanticRequest(question=question, target_id="102"), interpret)
    assert resolved.query_ir.subject == "102"
    payload = json.loads(
        client.messages.create.call_args.kwargs["messages"][0]["content"]
    )
    assert payload["question"] == "선택한 조사 대상의 2019년 청구는 몇 건이야?"
    assert "target_id" not in payload


@pytest.mark.parametrize(
    "stop,body,expected",
    [
        (
            "end_turn",
            wire_json(
                status="RESOLVED",
                metrics=["paid_amount_sum"],
                time_expression={"kind": "recent_months", "value": 6},
            ),
            "RESOLVED",
        ),
        ("refusal", "I cannot answer this request.", "ABSTAIN"),
        ("max_tokens", '{"status":', "ABSTAIN"),
        ("end_turn", '{"status":', "RETRY"),
    ],
)
def test_sdk_checks_stop_before_validating_structured_response(stop, body, expected):
    """Exercise the optional pinned SDK without credentials or a network connection."""
    anthropic = pytest.importorskip("anthropic")
    import httpx2

    def respond(request):
        schema_format = json.loads(request.content)["output_config"]["format"]
        expected = anthropic.transform_schema(_ClaudeIntent.model_json_schema())
        expected["properties"]["applied_rules"]["items"]["enum"] = load_catalog(
            INSURANCE_CATALOG
        ).active_semantic_rule_ids
        assert schema_format == {"type": "json_schema", "schema": expected}
        schema = schema_format["schema"]
        period = schema["$defs"]["_ClaudePeriod"]
        for obj in (schema, period):
            assert set(obj["properties"]) == set(obj["required"])
            assert obj["additionalProperties"] is False
        encoded = json.dumps(schema)
        assert '"anyOf"' not in encoded and '"oneOf"' not in encoded
        assert "needs_metric_confirmation" not in encoded
        assert "pending_clarification" not in encoded
        return httpx2.Response(
            200,
            json={
                "id": "fixture",
                "type": "message",
                "role": "assistant",
                "model": "fixture",
                "content": [{"type": "text", "text": body}],
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        )

    with anthropic.Anthropic(
        api_key="offline-fixture",
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as client:
        result = resolve(
            INSURANCE_SAMPLE,
            claude_interpreter("fixture", mock_data_only=True, client=client),
        )
    assert result.status == expected
    if expected == "RESOLVED":
        assert result.query_ir.period.start == "2020-01"
        assert result.query_ir.period.date_type == "payment_month"


@pytest.mark.parametrize(
    "period",
    [
        None,
        {"kind": "range", "start": "2018-01", "end": "2018-03"},
        {"kind": "year", "year": 2018},
        {"kind": "month", "month": "2018-03"},
        {"kind": "recent_months", "value": 6},
        {"kind": "this_year"},
        {"kind": "last_year"},
        {"kind": "this_month"},
        {"kind": "inherit"},
    ],
)
def test_wire_period_preserves_domain_intent(period):
    fields = {
        "status": "CLARIFY",
        "time_expression": period,
        "clarification": "어느 월 기준인가요?",
        "clarify_options": ["사고월", "지급월"],
        "pending_action": "continue",
        "changed_conditions": ["time_expression"],
        "requires_input": True,
    }
    wire = _ClaudeIntent.model_validate_json(wire_json(**fields), strict=True)
    assert wire.to_domain() == InterpretedIntent(**fields)


@pytest.mark.parametrize(
    "overrides",
    [
        {"time_expression": {"kind": "", "year": 2018}},
        {"time_expression": {"kind": "year", "year": 0}},
        {"time_expression": {"kind": "month", "month": "2018-13"}},
        {"time_expression": {"kind": "year", "year": "2018"}},
        {"time_expression": None},
        {"status": "BLOCK", "reason": "합성 중단"},
        {"status": "CLARIFY"},
        {"clarify_options": ["사고월"]},
        {"needs_metric_confirmation": True},
    ],
)
@pytest.mark.usefixtures("claude_sdk")
def test_invalid_wire_output_retries(overrides):
    body = json.loads(wire_json(status="RESOLVED", metrics=["claim_count"]))
    overrides = overrides.copy()
    if isinstance(period := overrides.pop("time_expression", {}), dict):
        body["time_expression"].update(period)
    else:
        body["time_expression"] = period
    body.update(overrides)
    client = Mock()
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text=json.dumps(body))],
    )
    result = resolve(
        INSURANCE_SAMPLE,
        claude_interpreter("fixture", mock_data_only=True, client=client),
    )
    assert result.status == "RETRY"
    assert result.query_ir is None


@pytest.mark.parametrize("python_rule", ["period_required", "default_time_dimension"])
@pytest.mark.usefixtures("claude_sdk")
def test_invalid_rule_from_nonconforming_client_still_retries(python_rule):
    client = Mock()
    body = wire_json(
        status="RESOLVED",
        metrics=["claim_count"],
        time_expression={"kind": "year", "year": 2019},
        applied_rules=[python_rule],
    )
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text=body)]
    )
    result = resolve(
        INSURANCE_SAMPLE,
        claude_interpreter("fixture", mock_data_only=True, client=client),
    )
    assert result.status == "RETRY"
    assert result.query_ir is None
