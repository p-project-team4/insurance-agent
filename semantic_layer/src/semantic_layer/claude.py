from pydantic import ValidationError

from .models import SemanticResult
from .service import (
    BUNDLED_CATALOG,
    CatalogPrompt,
    Interpreter,
    build_prompt,
    load_catalog,
)


def claude_interpreter(model: str, *, client=None) -> Interpreter:
    """공유용 합성 카탈로그 전용. 호출자는 승인된 입력만 제공한다."""
    bundled_dir = BUNDLED_CATALOG
    if bundled_dir.resolve() != bundled_dir:
        raise ValueError(
            "번들 합성 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다."
        )
    allowed_prompt = build_prompt(load_catalog(bundled_dir))
    if client is None:
        from anthropic import Anthropic

        client = Anthropic()

    def interpret(prompt: str, request_json: str) -> SemanticResult:
        if (
            not isinstance(prompt, CatalogPrompt)
            or prompt.catalog_dir != bundled_dir
            or prompt != allowed_prompt
        ):
            raise ValueError("Claude 어댑터는 번들 합성 카탈로그만 허용합니다.")
        try:
            message = client.messages.parse(
                model=model,
                max_tokens=1024,
                system=str(prompt),
                messages=[{"role": "user", "content": request_json}],
                output_format=SemanticResult,
            )
        except ValidationError:
            return SemanticResult(
                status="ABSTAIN", reason="의미 해석 출력이 계약과 일치하지 않습니다."
            )
        if message.stop_reason != "end_turn" or message.parsed_output is None:
            return SemanticResult(
                status="ABSTAIN", reason="완전한 구조화 응답을 얻지 못했습니다."
            )
        return message.parsed_output

    return interpret
