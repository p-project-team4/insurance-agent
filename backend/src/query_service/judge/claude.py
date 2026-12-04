"""Claude로 Judge를 부른다. semantic_layer.claude와 같은 방식(messages.parse + Structured Outputs).

- 프롬프트에는 semantic_layer에 번들된 공유용 합성 카탈로그만 넣는다.
- 응답이 JudgeVerdict 형식과 다르거나, 잘렸거나(max_tokens), 거절되면 None(판정 실패)을 돌려준다.
  검사를 못 했으니 통과시키지 않는다 (decision.py가 ABSTAIN_JUDGE_FAILED로 바꾼다).
- API 연결 오류 같은 예외는 잡지 않고 그대로 올린다. 공용 규칙대로 API가 ERROR로 바꾼다.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import ValidationError
from semantic_layer.service import BUNDLED_CATALOG, load_catalog

from query_service.judge.models import JudgeRequest, JudgeVerdict
from query_service.judge.prompt import build_judge_prompt

# JudgeRequest → 판정. None은 판정 실패.
Judge = Callable[[JudgeRequest], JudgeVerdict | None]

MAX_TOKENS = 1024


def claude_judge(model: str, *, client=None) -> Judge:
    """Claude Judge를 만든다. client가 없으면 anthropic.Anthropic()을 쓴다 (ANTHROPIC_API_KEY)."""
    if BUNDLED_CATALOG.resolve() != BUNDLED_CATALOG:
        raise ValueError("번들 합성 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다.")
    system = build_judge_prompt(load_catalog(BUNDLED_CATALOG))
    if client is None:
        from anthropic import Anthropic

        client = Anthropic()

    def judge(request: JudgeRequest) -> JudgeVerdict | None:
        try:
            message = client.messages.parse(
                model=model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": request.model_dump_json()}],
                output_format=JudgeVerdict,
            )
        except ValidationError:
            return None
        if message.stop_reason != "end_turn" or message.parsed_output is None:
            return None
        return message.parsed_output

    return judge
