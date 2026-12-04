"""Claude adapter for packaged catalogs and trusted mock-data environments."""

import re

from .intent import InterpretedIntent
from .models import SemanticRequest
from .prompt import build_prompt
from .service import (
    BUNDLED_CATALOG,
    INSURANCE_CATALOG,
    CatalogPrompt,
    Interpreter,
    load_catalog,
)

# Catch recognizable contact/identity values accidentally pasted into a mock query.
# The caller is responsible for the provenance of free text in this environment.
_PRIVATE_VALUE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[\w-]+|(?<!\d)01[016789][ -]?\d{3,4}[ -]?\d{4}(?!\d)"
    r"|(?<!\d)\d{6}[- ]?[1-4]\d{6}(?!\d)"
)


def claude_interpreter(
    model: str, *, mock_data_only: bool = False, client=None
) -> Interpreter:
    """Enable at composition time for a deployment using exclusively mock inputs."""
    if mock_data_only is not True:
        raise ValueError("Claude는 모의 데이터 전용 환경에서만 사용할 수 있습니다.")
    allowed_prompts = {}
    for directory in (BUNDLED_CATALOG, INSURANCE_CATALOG):
        if directory.resolve() != directory:
            raise ValueError(
                "번들 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다."
            )
        allowed_prompts[directory] = build_prompt(load_catalog(directory))
    from anthropic import Anthropic, transform_schema

    if client is None:
        client = Anthropic()
    output_config = {
        "format": {
            "type": "json_schema",
            "schema": transform_schema(InterpretedIntent.model_json_schema()),
        }
    }

    def interpret(prompt: str, request_json: str) -> InterpretedIntent:
        if (
            not isinstance(prompt, CatalogPrompt)
            or allowed_prompts.get(prompt.catalog_dir) != prompt
        ):
            raise ValueError("Claude 어댑터는 승인된 번들 카탈로그만 허용합니다.")

        request = SemanticRequest.model_validate_json(request_json)
        if any(
            ir is not None and ir.subject != request.target_id
            for ir in (request.previous_ir, request.attempted_ir)
        ):
            return InterpretedIntent(
                status="BLOCK",
                reason="다른 대상자의 조회 맥락입니다.",
            )

        ir_fields = {"role", "metrics", "dimensions", "group_by", "period"}
        payload = request.model_dump_json(
            include={
                "question": True,
                "data_reference_month": True,
                "feedback": True,
                "previous_ir": ir_fields,
                "attempted_ir": ir_fields,
            }
        )
        if _PRIVATE_VALUE.search(payload):
            return InterpretedIntent(
                status="BLOCK", reason="모의 조회에 식별정보를 포함할 수 없습니다."
            )

        # Check the stop reason on the raw message before attempting JSON validation.
        message = client.messages.create(
            model=model,
            max_tokens=1024,
            system=str(prompt),
            messages=[{"role": "user", "content": payload}],
            output_config=output_config,
        )
        if message.stop_reason == "end_turn":
            for block in message.content:
                if block.type == "text":
                    return InterpretedIntent.model_validate_json(block.text)
        return InterpretedIntent(
            status="ABSTAIN", reason="완전한 구조화 응답을 얻지 못했습니다."
        )

    return interpret
