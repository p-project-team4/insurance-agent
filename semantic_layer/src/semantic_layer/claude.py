"""Claude adapter for packaged catalogs and trusted mock-data environments."""

import copy
import re
from typing import Literal, Self

from insurance_common import QueryIR
from pydantic import ValidationError

from .clarification import ClarificationPrompt, PendingClarification, short_reply
from .grounding import CatalogGrounding
from .intent import (
    CalendarMonth,
    InheritedField,
    IntentConditions,
    InterpretedIntent,
    Model,
    MonthRange,
    repeated_slot_updates,
)
from .models import SemanticRequest, SemanticResult
from .output_errors import output_error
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
from .wire import resolve_inherit_changed_updates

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
        "all_available",
        "inherit",
    ]
    start: str
    end: str
    month: str
    year: int
    value: int

    def canonicalized(
        self,
        *,
        data_start_month: str | None = None,
        data_reference_month: str | None = None,
    ) -> Self:
        if self.kind == "all_available":
            if self.month or self.year != 0 or self.value != 0:
                return self
            if not (self.start or self.end):
                return self
            if not data_start_month or not data_reference_month:
                return self
            if self.start in ("", data_start_month) and self.end in (
                "",
                data_reference_month,
            ):
                return self.model_copy(update={"start": "", "end": ""})
            return self
        if self.kind == "month":
            if (
                self.value != 0
                or not self.month
                or self.start not in ("", self.month)
                or self.end not in ("", self.month)
            ):
                return self
            try:
                CalendarMonth(kind="month", month=self.month)
            except ValidationError:
                raise output_error(
                    "invalid_month", ("time_expression", "month")
                ) from None
            expected_year = int(self.month[:4])
            if self.year not in (0, expected_year):
                return self
            if not (self.start or self.end or self.year):
                return self
            return self.model_copy(update={"start": "", "end": "", "year": 0})
        if self.kind == "year":
            if self.month or self.value != 0 or not (1 <= self.year <= 9999):
                return self
            year_start = f"{self.year:04}-01"
            year_end = f"{self.year:04}-12"
            if (self.start, self.end) == (year_start, year_end):
                return self.model_copy(update={"start": "", "end": ""})
            return self
        if self.kind == "range":
            if self.month or self.value != 0 or not (self.start and self.end):
                return self
            try:
                MonthRange(kind="range", start=self.start, end=self.end)
            except ValidationError:
                return self
            if (
                self.year
                and self.start[:4] == self.end[:4]
                and self.year == int(self.start[:4])
            ):
                return self.model_copy(update={"year": 0})
            return self
        return self

    def to_domain(self) -> dict | None:
        used = _PERIOD_FIELDS.get(self.kind, ())
        unused = [
            ("time_expression", name)
            for name in ("start", "end", "month", "year", "value")
            if name not in used and getattr(self, name)
        ]
        if unused:
            raise output_error("unused_period_field", *unused)
        if not self.kind:
            return None
        return self.model_dump(include={"kind", *used})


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

    def canonicalized(
        self,
        previous: QueryIR | None,
        *,
        question: str | None = None,
        grounding: CatalogGrounding | None = None,
        data_start_month: str | None = None,
        data_reference_month: str | None = None,
    ) -> Self:
        if (
            self.status in ("ABSTAIN", "BLOCK")
            and self.reason.strip()
            and not self.clarification.strip()
            and not self.clarify_options
            and (not self.target_change or self.status == "BLOCK")
        ):
            return self.model_copy(
                update={
                    "metrics": [],
                    "dimensions": [],
                    "group_by": [],
                    "role": "",
                    "time_expression": _ClaudePeriod(
                        kind="", start="", end="", month="", year=0, value=0
                    ),
                    "time_dimension": "",
                    "inherit": [],
                    "changed_conditions": [],
                }
            )
        updates: dict[str, object] = {
            "time_expression": self.time_expression.canonicalized(
                data_start_month=data_start_month,
                data_reference_month=data_reference_month,
            )
        }
        if self.status == "CLARIFY" and self.clarification.strip() and self.reason:
            updates["reason"] = ""
        updates.update(
            resolve_inherit_changed_updates(
                self, previous, question=question, grounding=grounding
            )
        )
        candidate = self.model_copy(update=updates)
        repeated = repeated_slot_updates(candidate, previous, empty_scalar="")
        return candidate.model_copy(update=repeated) if repeated else candidate

    def to_domain(
        self,
        confirmed: IntentConditions | None = None,
        *,
        previous: QueryIR | None = None,
        question: str | None = None,
        grounding: CatalogGrounding | None = None,
        data_start_month: str | None = None,
        data_reference_month: str | None = None,
    ) -> InterpretedIntent:
        # Pending responses use confirmed slots and the service's user-evidence merge.
        canonical = self.canonicalized(
            previous if confirmed is None else None,
            question=question,
            grounding=grounding,
            data_start_month=data_start_month,
            data_reference_month=data_reference_month,
        )
        values = canonical.model_dump(exclude={"time_expression"})
        for field in (
            "role",
            "time_dimension",
            "pending_action",
            "clarification",
            "reason",
        ):
            values[field] = values[field] or None
        return InterpretedIntent.validate_for_request(
            {**values, "time_expression": canonical.time_expression.to_domain()},
            reference=confirmed if confirmed is not None else previous,
        )


_WIRE_INSTRUCTIONS = """
Structured Output JSON
위 예시에는 사용하지 않는 필드가 생략되어 있다. 실제 출력에는 스키마의 모든 필드를 포함한다.
사용하지 않는 문자열은 "", 배열은 [], 불리언은 false를 쓴다.
inherit에 넣은 metrics·dimensions·group_by는 [], role·time_dimension은 ""로 반환한다.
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
    pending_output_configs = {}
    groundings = {}
    for directory in (BUNDLED_CATALOG, INSURANCE_CATALOG):
        if directory.resolve() != directory:
            raise ValueError(
                "번들 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다."
            )
        catalog = load_catalog(directory)
        allowed_prompts[directory] = build_prompt(catalog)
        groundings[directory] = CatalogGrounding(catalog)
        schema = transform_schema(_ClaudeIntent.model_json_schema())
        rules = schema["properties"]["applied_rules"]
        if catalog.active_semantic_rule_ids:
            rules["items"]["enum"] = catalog.active_semantic_rule_ids
        else:
            rules["maxItems"] = 0
        output_configs[directory] = {
            "format": {"type": "json_schema", "schema": schema}
        }
        pending_schema = copy.deepcopy(schema)
        pending_schema["properties"]["pending_action"]["enum"] = [
            "continue",
            "new_question",
            "cancel",
        ]
        pending_output_configs[directory] = {
            "format": {"type": "json_schema", "schema": pending_schema}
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

        def redact(text: str) -> str:
            return redact_target_mentions(text, request.target_id)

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
            request = request.model_copy(
                update={
                    "question": redact(request.question),
                    "pending_clarification": pending.map_text(redact),
                    "feedback": [redact(item) for item in request.feedback],
                    "previous_ir": None,
                }
            )
        else:
            request = request.model_copy(
                update={
                    "question": redact(request.question),
                    "feedback": [redact(item) for item in request.feedback],
                }
            )
        ir_fields = {"role", "metrics", "dimensions", "group_by", "period"}
        include = {
            "question": True,
            "data_reference_month": True,
            "data_start_month": True,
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
        active_config = (
            pending_output_configs[prompt.catalog_dir]
            if pending is not None
            else output_configs[prompt.catalog_dir]
        )
        message = client.messages.create(
            model=model,
            max_tokens=4096,
            system=f"{prompt}\n\n{_WIRE_INSTRUCTIONS}",
            messages=[{"role": "user", "content": payload}],
            thinking={"type": "disabled"},
            output_config=active_config,
        )
        if message.stop_reason == "end_turn":
            for block in message.content:
                if block.type == "text":
                    try:
                        intent = _ClaudeIntent.model_validate_json(
                            block.text, strict=True
                        ).to_domain(
                            pending.conditions if pending else None,
                            previous=request.previous_ir,
                            question=request.question,
                            grounding=groundings[prompt.catalog_dir],
                            data_start_month=request.data_start_month,
                            data_reference_month=request.data_reference_month,
                        )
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
