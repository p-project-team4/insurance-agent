"""Claude로 Judge를 부른다. semantic_layer.claude와 같은 규칙과 호출 방식을 따른다 (PR #36).

- 모의 데이터 전용 환경(mock_data_only=True)에서만 만들 수 있다.
- 프롬프트에는 semantic_layer에 번들된 카탈로그만 넣는다. 기본은 해석기와 같은 보험 카탈로그다.
- 조사 대상 ID(subject)는 Claude로 보내지 않는다. 판정에 필요 없는 값이다.
- 응답이 JudgeVerdict 형식과 다르면 같은 입력으로 한 번 더 부른다 (FORMAT_RETRIES).
  그래도 다르거나, 응답이 잘렸거나 거절되면(stop_reason이 end_turn이 아님)
  None(판정 실패)을 돌려준다. 검사를 못 했으니 통과시키지 않는다 (decision.py가
  ABSTAIN_JUDGE_FAILED로 바꾼다).
- API 연결 오류 같은 예외는 잡지 않고 그대로 올린다. 공용 규칙대로 API가 ERROR로 바꾼다.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError
from semantic_layer.claude import contains_private_value
from semantic_layer.service import (
    BUNDLED_CATALOG,
    INSURANCE_CATALOG,
    load_catalog,
    redact_target_mentions,
)

from query_service.judge.models import JudgeRequest, JudgeVerdict
from query_service.judge.prompt import build_judge_prompt

# JudgeRequest → 판정. None은 판정 실패.
Judge = Callable[[JudgeRequest], JudgeVerdict | None]

MAX_TOKENS = 1024
# 응답이 JudgeVerdict 형식 규칙에 어긋났을 때(예: RETRY인데 error_types가 빔) 다시 부르는 횟수.
# 오류 주입 138번 중 4~5번이 이 이유로 답을 보류했다 (2026-12-09). 판정 내용은 건드리지 않는다.
FORMAT_RETRIES = 1
ALLOWED_CATALOGS = (BUNDLED_CATALOG, INSURANCE_CATALOG)
# Claude로 보내는 IR 필드. subject(조사 대상 ID)는 뺀다.
IR_FIELDS = {"role", "metrics", "dimensions", "group_by", "period"}


def _output_config() -> dict:
    """Structured Outputs 설정. anthropic이 없는 테스트 환경에서는 스키마를 그대로 쓴다."""
    schema = JudgeVerdict.model_json_schema()
    try:
        from anthropic import transform_schema
    except ImportError:
        pass
    else:
        schema = transform_schema(schema)
    return {"format": {"type": "json_schema", "schema": schema}}


def claude_judge(
    model: str,
    *,
    mock_data_only: bool = False,
    catalog_dir: Path = INSURANCE_CATALOG,
    client=None,
) -> Judge:
    """Claude Judge를 만든다. client가 없으면 anthropic.Anthropic()을 쓴다 (ANTHROPIC_API_KEY)."""
    if mock_data_only is not True:
        raise ValueError("Claude는 모의 데이터 전용 환경에서만 사용할 수 있습니다.")
    if catalog_dir not in ALLOWED_CATALOGS:
        raise ValueError("Judge 프롬프트에는 번들 카탈로그만 넣을 수 있습니다.")
    if catalog_dir.resolve() != catalog_dir:
        raise ValueError("번들 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다.")
    system = build_judge_prompt(load_catalog(catalog_dir))
    if client is None:
        from anthropic import Anthropic

        client = Anthropic()
    output_config = _output_config()

    def judge(request: JudgeRequest) -> JudgeVerdict | None:
        fields = {"question": True, "query_ir": IR_FIELDS, "previous_ir": IR_FIELDS}
        if request.confirmed_context:
            fields["confirmed_context"] = True
            request = request.model_copy(
                update={
                    "confirmed_context": [
                        redact_target_mentions(t, request.query_ir.subject)
                        for t in request.confirmed_context
                    ],
                    "question": redact_target_mentions(request.question, request.query_ir.subject),
                }
            )
        payload = request.model_dump_json(include=fields)
        if contains_private_value(payload):
            return None
        for _ in range(1 + FORMAT_RETRIES):
            message = client.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": payload}],
                output_config=output_config,
            )
            # 잘림·거절 여부를 형식 검증보다 먼저 확인한다. 이 경우는 다시 부르지 않는다.
            if message.stop_reason != "end_turn":
                return None
            text = next((block.text for block in message.content if block.type == "text"), None)
            if text is None:
                return None
            try:
                return JudgeVerdict.model_validate_json(text)
            except ValidationError:
                continue  # 형식 규칙에 어긋난 응답. 같은 입력으로 한 번 더 부른다
        return None

    return judge
