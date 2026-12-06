"""Claude adapter for packaged catalogs and trusted mock-data environments."""

import re
from typing import Literal, Self

from pydantic import ValidationError, model_validator

from .clarification import ClarificationPrompt, PendingClarification, short_reply
from .intent import InheritedField, IntentConditions, InterpretedIntent, Model
from .models import SemanticRequest, SemanticResult
from .prompt import build_prompt
from .service import (
    BUNDLED_CATALOG,
    INSURANCE_CATALOG,
    CatalogPrompt,
    Interpreter,
    check_request_target,
    load_catalog,
    redact_target_mentions,
)

# Catch recognizable contact/identity values accidentally pasted into a mock query.
# The caller is responsible for the provenance of free text in this environment.
_PRIVATE_VALUE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[\w-]+|(?<!\d)01[016789][ -]?\d{3,4}[ -]?\d{4}(?!\d)"
    r"|(?<!\d)\d{6}[- ]?[1-4]\d{6}(?!\d)"
)

_PERIOD_FIELDS = {
    "range": ("start", "end"),
    "year": ("year",),
    "month": ("month",),
    "recent_months": ("value",),
}


class _ClaudePeriod(Model):
    kind: Literal[
        "",
        "range",
        "year",
        "month",
        "recent_months",
        "this_year",
        "last_year",
        "this_month",
        "inherit",
    ]
    start: str
    end: str
    month: str
    year: int
    value: int

    @model_validator(mode="after")
    def check_unused_fields(self) -> Self:
        used = _PERIOD_FIELDS.get(self.kind, ())
        if any(
            getattr(self, name)
            for name in ("start", "end", "month", "year", "value")
            if name not in used
        ):
            raise ValueError("기간 종류에 해당하지 않는 필드는 비워야 합니다.")
        return self

    def to_domain(self) -> dict | None:
        if not self.kind:
            return None
        return self.model_dump(include={"kind", *_PERIOD_FIELDS.get(self.kind, ())})


class _ClaudeIntent(Model):
    """Required wire fields keep the Structured Outputs grammar small."""

    status: Literal["RESOLVED", "CLARIFY", "BLOCK", "ABSTAIN"]
    metrics: list[str]
    dimensions: list[str]
    group_by: list[str]
    role: Literal["", "insured", "victim"]
    time_expression: _ClaudePeriod
    time_dimension: str
    requires_input: bool
    clarify_options: list[str]
    changed_conditions: list[Literal[InheritedField, "time_expression"]]
    pending_action: Literal["", "continue", "new_question", "cancel"]
    inherit: list[InheritedField]
    target_change: bool
    clarification: str
    reason: str
    applied_rules: list[str]

    def to_domain(self, confirmed: IntentConditions | None = None) -> InterpretedIntent:
        values = self.model_dump(exclude={"time_expression"})
        for field in (
            "role",
            "time_dimension",
            "pending_action",
            "clarification",
            "reason",
        ):
            values[field] = values[field] or None
        return InterpretedIntent.model_validate(
            {**values, "time_expression": self.time_expression.to_domain()},
            context=confirmed,
        )


_WIRE_INSTRUCTIONS = """
Structured Output JSON
위 예시에는 사용하지 않는 필드가 생략되어 있다. 실제 출력에는 스키마의 모든 필드를 포함한다.
사용하지 않는 문자열은 "", 배열은 [], 불리언은 false를 쓴다.
time_expression은 항상 kind, start, end, month, year, value를 포함한다.
기간이 없으면 kind는 ""이다. range는 start·end, month는 month(모두 YYYY-MM),
year는 year, recent_months는 value만 채운다. 나머지 기간 종류는 kind만 채운다.
사용하지 않는 기간 문자열은 "", 정수는 0을 쓴다.
""".strip()


def contains_private_value(text: str) -> bool:
    return bool(_PRIVATE_VALUE.search(text))


def claude_interpreter(
    model: str, *, mock_data_only: bool = False, client=None
) -> Interpreter:
    """Enable at composition time for a deployment using exclusively mock inputs."""
    if mock_data_only is not True:
        raise ValueError("Claude는 모의 데이터 전용 환경에서만 사용할 수 있습니다.")
    from anthropic import Anthropic, transform_schema

    allowed_prompts = {}
    output_configs = {}
    for directory in (BUNDLED_CATALOG, INSURANCE_CATALOG):
        if directory.resolve() != directory:
            raise ValueError(
                "번들 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다."
            )
        catalog = load_catalog(directory)
        allowed_prompts[directory] = build_prompt(catalog)
        schema = transform_schema(_ClaudeIntent.model_json_schema())
        rules = schema["properties"]["applied_rules"]
        if catalog.active_semantic_rule_ids:
            rules["items"]["enum"] = catalog.active_semantic_rule_ids
        else:
            rules["maxItems"] = 0
        output_configs[directory] = {
            "format": {"type": "json_schema", "schema": schema}
        }

    if client is None:
        client = Anthropic()

    def interpret(prompt: str, request_json: str) -> InterpretedIntent:
        if (
            not isinstance(prompt, CatalogPrompt)
            or allowed_prompts.get(prompt.catalog_dir) != prompt
        ):
            raise ValueError("Claude 어댑터는 승인된 번들 카탈로그만 허용합니다.")

        request = SemanticRequest.model_validate_json(request_json)
        pending = request.pending_clarification
        if (pending and pending.target_id != request.target_id) or any(
            ir is not None and ir.subject != request.target_id
            for ir in (request.previous_ir, request.attempted_ir)
        ):
            return InterpretedIntent(
                status="BLOCK",
                reason="다른 대상자의 조회 맥락입니다.",
            )

        if pending:
            if prompt.catalog_dir == INSURANCE_CATALOG:
                checked = check_request_target(request)
                if isinstance(checked, SemanticResult):
                    return InterpretedIntent(
                        status=checked.status,
                        reason=checked.reason,
                        clarification=checked.clarification,
                    )
                request = checked
                pending = checked.pending_clarification

            # Detector options may interpolate the selected ID without a subject label.
            def redact(text: str) -> str:
                return redact_target_mentions(text, request.target_id)

            request = request.model_copy(
                update={
                    "question": redact(request.question),
                    "pending_clarification": pending.map_text(redact),
                    "previous_ir": None,
                }
            )
        ir_fields = {"role", "metrics", "dimensions", "group_by", "period"}
        include = {
            "question": True,
            "data_reference_month": True,
            "feedback": True,
            "pending_clarification": {
                "original_question": True,
                "prompt": {"message", "options", "requires_input"},
                "exchanges": {
                    "__all__": {
                        "prompt": {"message", "options", "requires_input"},
                        "reply": True,
                    }
                },
                "conditions": {
                    "metrics",
                    "role",
                    "group_by",
                    "dimensions",
                    "time_dimension",
                    "time_expression",
                },
            },
            "previous_ir": ir_fields,
            "attempted_ir": ir_fields,
        }
        payload = request.model_dump_json(include=include)
        classify_only = contains_private_value(payload)
        if classify_only:
            blocked = InterpretedIntent(
                status="BLOCK", reason="모의 조회에 식별정보를 포함할 수 없습니다."
            )
            if (
                not pending
                or short_reply(request.question, pending)[0] is not None
                or not any(
                    contains_private_value(option)
                    for clarification in (
                        pending.prompt,
                        *(turn.prompt for turn in pending.exchanges),
                    )
                    for option in clarification.options
                )
                or any(
                    contains_private_value(text)
                    for text in pending.policy_inputs(request.question)
                )
            ):
                return blocked
            # Only classify a clean, potentially independent question. No past text,
            # conditions or retry context may be carried through the privacy refusal.
            pending = PendingClarification(
                target_id=request.target_id,
                original_question="",
                prompt=ClarificationPrompt(message=""),
            )
            payload = request.model_copy(
                update={
                    "pending_clarification": pending,
                    "attempted_ir": None,
                    "feedback": [],
                }
            ).model_dump_json(include=include)
            if contains_private_value(payload):
                return blocked

        # Check the stop reason on the raw message before attempting JSON validation.
        message = client.messages.create(
            model=model,
            max_tokens=1024,
            system=f"{prompt}\n\n{_WIRE_INSTRUCTIONS}",
            messages=[{"role": "user", "content": payload}],
            output_config=output_configs[prompt.catalog_dir],
        )
        if message.stop_reason == "end_turn":
            for block in message.content:
                if block.type == "text":
                    try:
                        intent = _ClaudeIntent.model_validate_json(
                            block.text, strict=True
                        ).to_domain(pending.conditions if pending else None)
                    except ValidationError:
                        if classify_only:
                            return blocked
                        raise
                    if classify_only and (
                        intent.pending_action != "new_question"
                        or intent.status not in ("RESOLVED", "CLARIFY")
                        or intent.target_change
                    ):
                        return blocked
                    return intent
        if classify_only:
            return blocked
        return InterpretedIntent(
            status="ABSTAIN", reason="완전한 구조화 응답을 얻지 못했습니다."
        )

    return interpret
