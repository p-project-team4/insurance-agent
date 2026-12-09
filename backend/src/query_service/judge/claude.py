"""Claude로 Judge를 부른다. semantic_layer.claude와 같은 규칙과 호출 방식을 따른다 (PR #36).

- 모의 데이터 전용 환경(mock_data_only=True)에서만 만들 수 있다.
- 프롬프트에는 semantic_layer에 번들된 카탈로그만 넣는다. 기본은 해석기와 같은 보험 카탈로그다.
- 조사 대상 ID(subject)는 Claude로 보내지 않는다. 판정에 필요 없는 값이다.
- 응답이 잘렸거나 거절되면(stop_reason이 end_turn이 아님), 또는 JudgeVerdict 형식과 다르면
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

# JudgeVerdict JSON은 verdict·error_types·1~2문장 reason·선택지로 구성되어
# thinking 비활성 시 통상 80~250토큰(최대 ~450토큰)이다. 2048은 4배 이상 여유를 두면서도
# 과도한 출력 예산을 막고, thinking={"type": "disabled"}로 적응형 사고 잘림(#78)을 방지한다.
MAX_TOKENS = 2048
THINKING: dict[str, str] = {"type": "disabled"}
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
    max_tokens: int = MAX_TOKENS,
    thinking: dict[str, object] | None = None,
) -> Judge:
    """Claude Judge를 만든다. client가 없으면 anthropic.Anthropic()을 쓴다 (ANTHROPIC_API_KEY)."""
    if mock_data_only is not True:
        raise ValueError("Claude는 모의 데이터 전용 환경에서만 사용할 수 있습니다.")
    if catalog_dir not in ALLOWED_CATALOGS:
        raise ValueError("Judge 프롬프트에는 번들 카탈로그만 넣을 수 있습니다.")
    if catalog_dir.resolve() != catalog_dir:
        raise ValueError("번들 카탈로그 디렉터리에 심볼릭 링크를 사용할 수 없습니다.")
    if max_tokens <= 0:
        raise ValueError("max_tokens는 양의 정수여야 합니다.")
    system = build_judge_prompt(load_catalog(catalog_dir))
    if client is None:
        from anthropic import Anthropic

        client = Anthropic()
    output_config = _output_config()
    thinking_config = THINKING if thinking is None else thinking

    def judge(request: JudgeRequest) -> JudgeVerdict | None:
        if (
            request.previous_ir is not None
            and request.previous_ir.subject != request.query_ir.subject
        ):
            return None
        target_id = request.query_ir.subject
        fields: dict[str, object] = {
            "question": True,
            "query_ir": IR_FIELDS,
            "previous_ir": IR_FIELDS,
        }
        updates: dict[str, object] = {
            "question": redact_target_mentions(request.question, target_id),
        }
        if request.confirmed_context:
            fields["confirmed_context"] = True
            updates["confirmed_context"] = [
                redact_target_mentions(t, target_id) for t in request.confirmed_context
            ]
        sanitized = request.model_copy(update=updates)
        payload = sanitized.model_dump_json(include=fields)
        if contains_private_value(payload):
            return None
        message = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": payload}],
            thinking=thinking_config,
            output_config=output_config,
        )
        # 잘림·거절 여부를 형식 검증보다 먼저 확인한다.
        if message.stop_reason != "end_turn":
            return None
        for block in message.content:
            if block.type == "text":
                try:
                    return JudgeVerdict.model_validate_json(block.text, strict=True)
                except ValidationError:
                    return None
        return None

    return judge
