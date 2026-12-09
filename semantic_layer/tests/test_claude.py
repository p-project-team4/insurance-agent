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


def test_explicit_inherited_metric_is_invalid_on_a_confirmed_initial_request():
    candidate = InterpretedIntent(
        status="RESOLVED", metrics=["accident_count"], inherit=["metrics"]
    )
    with pytest.raises(ValidationError, match="inherit_reference_missing"):
        InterpretedIntent.validate_for_request(candidate, reference=None)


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


PREVIOUS = QueryIR(
    subject=INSURANCE_SAMPLE.target_id,
    metrics=["accident_count", "claim_count"],
    dimensions=["accident_month"],
    group_by=["accident_month"],
    role="victim",
    period={"start": "2019-01", "end": "2019-12", "date_type": "accident_month"},
)
INHERITED = {
    "metrics": PREVIOUS.metrics,
    "dimensions": PREVIOUS.dimensions,
    "group_by": PREVIOUS.group_by,
    "role": PREVIOUS.role,
    "time_dimension": PREVIOUS.period.date_type,
}


def _wire_output(**fields):
    # Set invalid combinations on the wire without constructing a domain intent.
    values = json.loads(wire_json(status="RESOLVED"))
    period = fields.pop("time_expression", {})
    values["time_expression"].update(period)
    return {**values, **fields}


def _resolve_wire(client, body, request=INSURANCE_SAMPLE):
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text=json.dumps(body))],
    )
    return resolve(
        request, claude_interpreter("fixture", mock_data_only=True, client=client)
    )


def _resolve_return_shape(shape, fields, request):
    if shape == "claude":
        pytest.importorskip("anthropic")
        return _resolve_wire(Mock(), _wire_output(**fields), request)
    if shape == "typed":
        return resolve(request, lambda *_: InterpretedIntent(**fields))
    return resolve(request, lambda *_: fields)


@pytest.mark.parametrize("shape", ["dict", "typed", "claude"])
@pytest.mark.parametrize("edit", ["period", "group"])
def test_pending_edit_uses_server_evidence_for_every_return_shape(shape, edit):
    from semantic_layer.clarification import ClarificationPrompt, PendingClarification
    from semantic_layer.intent import IntentConditions

    pending = PendingClarification(
        target_id=PREVIOUS.subject,
        original_question="2018년 피보험자 사고 건수는?",
        prompt=ClarificationPrompt(message="어느 범위로 볼까요?"),
        conditions=IntentConditions(
            metrics=["accident_count"],
            role="insured",
            group_by=["accident_month"] if edit == "group" else [],
            time_expression={"kind": "year", "year": 2018},
        ),
    )
    if edit == "period":
        question = "2018년 9월로 좁혀 줘"
        change = {
            "time_expression": {"kind": "inherit"},
            "changed_conditions": ["time_expression"],
        }
        start = end = "2018-09"
    else:
        question = "월별 구분 없이 전체 합계로 보여 줘"
        change = {"inherit": ["group_by"], "changed_conditions": ["group_by"]}
        start, end = "2018-01", "2018-12"
    request = SemanticRequest(
        question=question,
        target_id=PREVIOUS.subject,
        pending_clarification=pending,
        previous_ir=PREVIOUS,
    )
    before = request.model_dump()
    result = _resolve_return_shape(
        shape, {"status": "RESOLVED", "pending_action": "continue", **change}, request
    )
    assert result.status == "RESOLVED"
    assert result.query_ir == QueryIR(
        subject=PREVIOUS.subject,
        role="insured",
        metrics=["accident_count"],
        period={"start": start, "end": end, "date_type": "accident_month"},
    )
    assert request.model_dump() == before


@pytest.mark.parametrize("shape", ["dict", "typed", "claude"])
@pytest.mark.parametrize("field", list(INHERITED))
def test_clarify_inheritance_checks_values_before_checkpoint(shape, field):
    fields = {
        "status": "CLARIFY",
        "clarification": "어느 기간인가요?",
        "inherit": [field],
        field: INHERITED[field],
    }
    request = SemanticRequest(
        target_id=PREVIOUS.subject,
        previous_ir=PREVIOUS,
        question="피해자 청구 건수와 사고 건수를 사고월 기준으로 사고월별로 알려 줘",
    )
    match = _resolve_return_shape(shape, fields, request)
    assert match.status == "CLARIFY" and match.query_ir is None
    assert getattr(match.pending_conditions, field) == INHERITED[field]

    different = {
        "metrics": list(reversed(PREVIOUS.metrics)),
        "dimensions": ["payment_month"],
        "group_by": ["payment_month"],
        "role": "insured",
        "time_dimension": "payment_month",
    }
    conflict = _resolve_return_shape(
        shape, {**fields, field: different[field]}, request
    )
    assert (
        conflict.status == "RETRY" and f"{field} [inherit_overlap]" in conflict.reason
    )
    assert conflict.pending_conditions is conflict.query_ir is None


@pytest.mark.parametrize("shape", ["dict", "typed", "claude"])
def test_initial_resolved_change_and_inherit_cannot_skip_validation(shape):
    fields = {
        "status": "RESOLVED",
        "pending_action": "new_question",
        "changed_conditions": ["group_by"],
        "inherit": ["group_by"],
    }
    result = _resolve_return_shape(shape, fields, INSURANCE_SAMPLE)
    assert result.status == "RETRY" and "group_by [inherit_changed]" in result.reason
    assert result.pending_conditions is result.query_ir is None


@pytest.mark.parametrize("shape", ["dict", "typed", "claude"])
def test_equal_resolved_slots_and_pending_restatement_across_shapes(shape):
    from semantic_layer.clarification import ClarificationPrompt, PendingClarification
    from semantic_layer.intent import IntentConditions

    request = SemanticRequest(
        target_id=PREVIOUS.subject,
        previous_ir=PREVIOUS,
        question="이전과 같은 조건으로 다시 보여 줘",
    )
    fields = {
        "status": "RESOLVED",
        "role": "victim",
        "inherit": ["metrics", "role", "time_dimension"],
        "time_expression": {"kind": "inherit"},
    }
    previous = _resolve_return_shape(shape, fields, request)
    assert previous.status == "RESOLVED"
    assert previous.query_ir == PREVIOUS.model_copy(
        update={"group_by": [], "dimensions": []}
    )
    pending = PendingClarification(
        target_id=PREVIOUS.subject,
        original_question="피보험자 사고 건수는?",
        prompt=ClarificationPrompt(message="어느 기간인가요?"),
        conditions=IntentConditions(role="insured", metrics=["accident_count"]),
    )
    request = request.model_copy(
        update={"pending_clarification": pending, "question": "피보험자로 2018년 9월"}
    )
    result = _resolve_return_shape(
        shape,
        {
            "status": "RESOLVED",
            "pending_action": "continue",
            "role": "insured",
            "inherit": ["role"],
            "changed_conditions": ["role", "time_expression"],
        },
        request,
    )
    assert result.status == "RESOLVED"
    assert result.query_ir == QueryIR(
        subject=PREVIOUS.subject,
        role="insured",
        metrics=["accident_count"],
        period={"date_type": "accident_month", "start": "2018-09", "end": "2018-09"},
    )


def test_clarify_exact_restatement_still_needs_user_evidence():
    request = SemanticRequest(
        target_id=PREVIOUS.subject, question="청구 건수는?", previous_ir=PREVIOUS
    )
    fields = {
        "status": "CLARIFY",
        "clarification": "어느 기간인가요?",
        "role": "victim",
        "inherit": ["role"],
        "metrics": ["claim_count"],
    }
    result = _resolve_return_shape("claude", fields, request)
    assert result.status == "CLARIFY" and result.pending_conditions.role is None
    assert result.pending_conditions.metrics == ["claim_count"]


@pytest.mark.parametrize("pending_action", ["", "continue", "new_question", "cancel"])
def test_exact_claude_duplicates_match_clean_output_and_preserve_inputs(
    claude_sdk, pending_action
):
    previous = PREVIOUS.model_copy(deep=True)
    before = previous.model_dump()
    clean = _wire_output(
        inherit=list(INHERITED),
        time_expression={"kind": "inherit"},
        pending_action=pending_action,
    )
    verbose = {**clean, **INHERITED}
    dto = _ClaudeIntent.model_validate_json(json.dumps(verbose), strict=True)
    canonical = dto.canonicalized(previous)
    assert canonical.canonicalized(previous) == canonical
    assert canonical.model_dump() == clean
    assert dto.model_dump() == verbose
    assert canonical.to_domain(previous=previous).inherit == list(INHERITED)

    request = INSURANCE_SAMPLE.model_copy(
        update={"previous_ir": previous, "question": "그 조건 그대로 다시 보여 줘"}
    )
    assert _resolve_wire(Mock(), verbose, request).query_ir == previous
    assert _resolve_wire(Mock(), clean, request).query_ir == previous
    assert previous.model_dump() == before
    assert dto.model_dump() == verbose


@pytest.mark.parametrize("inherit_basis", [True, False])
@pytest.mark.usefixtures("claude_sdk")
def test_claude_inherits_non_default_basis_or_uses_an_explicit_change(inherit_basis):
    previous = PREVIOUS.model_copy(update={"metrics": ["paid_amount_sum"]})
    question = (
        "같은 기간으로 다시 조회해 줘"
        if inherit_basis
        else "같은 기간 지급월 기준으로 조회해 줘"
    )
    request = INSURANCE_SAMPLE.model_copy(
        update={"previous_ir": previous, "question": question}
    )
    output = _wire_output(
        time_expression={"kind": "inherit"},
        time_dimension="accident_month" if inherit_basis else "payment_month",
        inherit=["metrics", "group_by", "dimensions", "role"]
        + (["time_dimension"] if inherit_basis else []),
        changed_conditions=[] if inherit_basis else ["time_dimension"],
    )
    result = _resolve_wire(Mock(), output, request)
    expected_period = previous.period.model_copy(
        update={"date_type": output["time_dimension"]}
    )
    assert result.status == "RESOLVED"
    assert result.query_ir == previous.model_copy(update={"period": expected_period})


@pytest.mark.parametrize(
    "field,explicit",
    [
        ("metrics", ["claim_count", "accident_count"]),
        ("dimensions", ["payment_month", "accident_month"]),
        ("group_by", ["payment_month", "accident_month"]),
        ("role", "insured"),
        ("time_dimension", "payment_month"),
    ],
)
@pytest.mark.usefixtures("claude_sdk")
def test_claude_distinct_values_and_reordered_arrays_are_not_duplicates(
    field, explicit
):
    previous = PREVIOUS
    if field in ("dimensions", "group_by"):
        previous = PREVIOUS.model_copy(update={field: list(reversed(explicit))})
    request = INSURANCE_SAMPLE.model_copy(update={"previous_ir": previous})
    output = _wire_output(inherit=[field], **{field: explicit})
    result = _resolve_wire(Mock(), output, request)
    assert result.status == "RETRY" and result.query_ir is None
    assert f"{field} [inherit_overlap]" in result.reason


@pytest.mark.parametrize("field", list(INHERITED))
@pytest.mark.parametrize("pending_action", ["", "continue", "new_question", "cancel"])
@pytest.mark.usefixtures("claude_sdk")
def test_claude_rejects_conflicting_changed_condition(field, pending_action):
    request = INSURANCE_SAMPLE.model_copy(update={"previous_ir": PREVIOUS})
    explicit = {field: INHERITED[field]} if not pending_action else {}
    result = _resolve_wire(
        Mock(),
        _wire_output(
            inherit=[field],
            changed_conditions=[field],
            pending_action=pending_action,
            **explicit,
        ),
        request,
    )
    assert result.status == "RETRY" and result.query_ir is None
    assert f"{field} [inherit_changed]" in result.reason


@pytest.mark.parametrize("has_previous", [False, True])
@pytest.mark.usefixtures("claude_sdk")
def test_claude_ignores_attempted_period_as_an_inheritance_source(has_previous):
    request = INSURANCE_SAMPLE.model_copy(
        update={
            "previous_ir": PREVIOUS.model_copy(update={"period": None})
            if has_previous
            else None,
            "attempted_ir": PREVIOUS,
        }
    )
    output = _wire_output(inherit=["time_dimension"], time_dimension="accident_month")
    result = _resolve_wire(Mock(), output, request)
    assert (
        result.status == "RETRY"
        and result.query_ir is None
        and result.attempted_ir is None
    )
    assert "time_dimension [inherit_reference_missing]" in result.reason


@pytest.mark.usefixtures("claude_sdk")
def test_claude_distinguishes_missing_and_conflicting_references_in_one_output():
    previous = PREVIOUS.model_copy(update={"period": None, "group_by": []})
    request = INSURANCE_SAMPLE.model_copy(update={"previous_ir": previous})
    output = _wire_output(
        inherit=["time_dimension", "group_by", "role"],
        time_dimension="accident_month",
        group_by=["accident_month"],
        role="insured",
    )
    result = _resolve_wire(Mock(), output, request)
    assert result.status == "RETRY" and result.query_ir is None
    assert "time_dimension [inherit_reference_missing]" in result.reason
    assert "group_by [inherit_reference_missing]" in result.reason
    assert "role [inherit_overlap]" in result.reason


@pytest.mark.parametrize(
    "endpoints",
    [{"start": "2018-09"}, {"end": "2018-09"}, {"start": "2018-09", "end": "2018-09"}],
)
@pytest.mark.usefixtures("claude_sdk")
def test_month_duplicates_are_idempotent_and_match_exact_month_ir(endpoints):
    clean = _wire_output(
        metrics=["claim_count"], time_expression={"kind": "month", "month": "2018-09"}
    )
    separate = dict(clean, time_expression={**clean["time_expression"], **endpoints})
    dto = _ClaudeIntent.model_validate_json(json.dumps(separate), strict=True)
    canonical = dto.canonicalized(None)
    assert canonical.model_dump() == clean
    assert canonical.canonicalized(None) == canonical
    request = INSURANCE_SAMPLE.model_copy(
        update={"question": "2018년 9월 청구 건수는?"}
    )
    detailed_ir = _resolve_wire(Mock(), separate, request).query_ir
    assert detailed_ir == _resolve_wire(Mock(), clean, request).query_ir
    assert detailed_ir.period.start == detailed_ir.period.end == "2018-09"
    assert dto.model_dump() == separate


@pytest.mark.parametrize(
    "period,field,code",
    [
        ({"start": "2018-08"}, "start", "unused_period_field"),
        ({"start": "2018-09", "end": "2018-10"}, "end", "unused_period_field"),
        ({"month": "2018-13", "end": "2018-13"}, "month", "invalid_month"),
        ({"month": ""}, "month", "string_pattern_mismatch"),
        ({"start": "2018-09", "year": 2019}, "year", "unused_period_field"),
        ({"end": "2018-09", "value": 1}, "value", "unused_period_field"),
        ({"start": "2018-09", "year": False}, "year", "int_type"),
        ({"end": "2018-09", "value": "0"}, "value", "int_type"),
        ({"end": None}, "end", "string_type"),
        (
            {"kind": "range", "start": "2018-09", "end": "2018-09"},
            "month",
            "unused_period_field",
        ),
        ({"kind": "year", "year": 2018}, "month", "unused_period_field"),
        ({"kind": "recent_months", "value": 1}, "month", "unused_period_field"),
        ({"kind": "this_month"}, "month", "unused_period_field"),
        ({"kind": "last_year"}, "month", "unused_period_field"),
        ({"kind": "this_year"}, "month", "unused_period_field"),
        ({"kind": "inherit"}, "month", "unused_period_field"),
        ({"kind": ""}, "month", "unused_period_field"),
    ],
)
@pytest.mark.usefixtures("claude_sdk")
def test_month_and_other_period_conflicts_still_require_a_retry(period, field, code):
    output = _wire_output(
        metrics=["claim_count"],
        time_expression={"kind": "month", "month": "2018-09", **period},
    )
    result = _resolve_wire(Mock(), output)
    assert result.status == "RETRY" and result.query_ir is None
    assert f"time_expression.{field} [{code}]" in result.reason


@pytest.mark.parametrize("missing", ["kind", "month", "start", "end", "year", "value"])
@pytest.mark.usefixtures("claude_sdk")
def test_period_wire_fields_remain_required(missing):
    output = _wire_output(
        metrics=["claim_count"],
        time_expression={"kind": "month", "month": "2018-09", "start": "2018-09"},
    )
    del output["time_expression"][missing]
    result = _resolve_wire(Mock(), output)
    assert result.status == "RETRY" and result.query_ir is None
    assert f"time_expression.{missing} [missing]" in result.reason


@pytest.mark.parametrize(
    "overrides",
    [
        {"time_expression": {"kind": "", "year": 2018}},
        {"time_expression": {"kind": "year", "year": 0}},
        {"time_expression": {"kind": "month", "month": "2018-13"}},
        {"time_expression": {"kind": "year", "year": "2018"}},
        {"time_expression": None},
        {"status": "BLOCK", "reason": ""},
        {"status": "BLOCK", "reason": "합성 중단", "clarification": "어느 쪽인가요?"},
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
