from pydantic import ValidationError

from .models import SemanticResult
from .service import Interpreter, build_prompt, load_catalog


def claude_interpreter(model: str, *, client=None) -> Interpreter:
    """공유용 합성 카탈로그 전용. 호출자는 승인된 입력만 제공한다."""
    if client is None:
        from anthropic import Anthropic

        client = Anthropic()
    allowed_prompt = build_prompt(load_catalog())

    def interpret(prompt: str, request_json: str) -> SemanticResult:
        if prompt != allowed_prompt:
            raise ValueError("Claude 어댑터는 번들 합성 카탈로그만 허용합니다.")
        try:
            message = client.messages.parse(
                model=model,
                max_tokens=1024,
                system=prompt,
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
