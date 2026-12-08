"""Fixed error codes and instructions for interpreter output validation."""

from pydantic import ValidationError
from pydantic_core import PydanticCustomError

_OUTPUT_ERRORS = {
    "inherit_overlap": (
        "명시한 조건을 동시에 계승할 수 없습니다. 계승하려면 명시값을 비우고, "
        "조건을 지정하거나 변경하려면 inherit에서 해당 필드를 빼세요."
    ),
    "inherit_reference_missing": (
        "이전 성공 조회에 이어받을 값이 없습니다. inherit에서 해당 필드를 빼고 "
        "사용자 요청에 근거 있는 명시값을 유지하세요."
    ),
    "inherit_changed": (
        "같은 조건을 변경하고 계승할 수 없습니다. 변경하거나 제거할 필드는 inherit에서 빼고, "
        "유지할 필드는 changed_conditions에서 빼세요."
    ),
    "period_inherit_changed": (
        "같은 기간을 변경하고 계승할 수 없습니다. 변경할 기간을 time_expression에 명시하거나, "
        "기존 기간을 유지할 때는 changed_conditions에서 time_expression을 빼세요."
    ),
    "unused_period_field": (
        "기간 종류에 해당하지 않는 필드는 비워야 합니다. "
        'kind에 맞는 필드만 채우고 나머지 문자열은 "", 정수는 0으로 반환하세요.'
    ),
    "invalid_month": "유효한 월이 필요합니다. 월을 YYYY-MM 형식으로 반환하세요.",
    "options_require_clarify": "clarify_options는 CLARIFY에서만 사용하고 다른 상태에서는 []로 반환하세요.",
    "resolved_has_stop_text": "RESOLVED에서는 reason과 clarification을 비우세요.",
    "stop_has_conditions": "BLOCK과 ABSTAIN에서는 조회 조건을 비우세요.",
    "target_change_requires_block": "대상이 변경되면 status를 BLOCK으로 반환하고 중단 사유를 쓰세요.",
    "clarify_requires_question": "CLARIFY에는 clarification에 재질문을 쓰고 reason을 비우세요.",
    "stop_requires_reason": "BLOCK과 ABSTAIN에는 reason에 중단 사유를 쓰고 clarification을 비우세요.",
}

_STRUCTURAL_ERRORS = {
    "json_invalid": "JSON을 완성할 수 없습니다. 스키마를 따르는 완전한 JSON 객체 하나를 반환하세요.",
    "missing": "필수 필드가 빠졌습니다. 스키마에서 요구하는 필드를 모두 반환하세요.",
    "extra_forbidden": "스키마에 없는 필드입니다. 정의된 속성만 반환하세요.",
    "model_type": "객체가 필요합니다. 스키마에 정의된 JSON 객체를 반환하세요.",
    "list_type": "배열이 필요합니다. 스키마에 맞는 배열을 반환하세요.",
    "string_type": "문자열이 필요합니다. 스키마에 맞는 문자열 값을 반환하세요.",
    "int_type": "정수가 필요합니다. 따옴표 없는 정수를 반환하세요.",
    "bool_type": "불리언이 필요합니다. true 또는 false를 반환하세요.",
    "literal_error": "허용되지 않은 값입니다. 스키마에서 지정한 값 중 하나를 반환하세요.",
    "union_tag_invalid": "지원되지 않는 기간 종류입니다. 스키마의 kind 중 하나를 반환하세요.",
    "union_tag_not_found": "기간 종류가 빠졌습니다. time_expression.kind를 지정하세요.",
    "string_pattern_mismatch": "유효한 월이 필요합니다. 월을 YYYY-MM 형식으로 반환하세요.",
    "greater_than_equal": "허용 범위를 벗어났습니다. 달력 연도는 1~9999, 최근 개월 수는 1 이상으로 지정하세요.",
    "less_than_equal": "허용 범위를 벗어났습니다. 달력 연도는 1~9999로 지정하세요.",
}
_FIELDS = frozenset(
    {
        "status",
        "metrics",
        "dimensions",
        "group_by",
        "role",
        "time_expression",
        "time_dimension",
        "requires_input",
        "clarify_options",
        "changed_conditions",
        "pending_action",
        "inherit",
        "target_change",
        "clarification",
        "reason",
        "applied_rules",
    }
)
_PERIOD_FIELDS = frozenset({"kind", "start", "end", "month", "year", "value"})
_MESSAGES = {**_STRUCTURAL_ERRORS, **_OUTPUT_ERRORS}
_FALLBACK = (
    "출력이 스키마와 일치하지 않습니다. 필드의 값과 상태를 확인해 다시 반환하세요."
)


def output_error(code: str, *locations: tuple[str, ...]) -> ValidationError:
    return output_field_errors([(code, location) for location in locations])


def output_field_errors(
    issues: list[tuple[str, tuple[str, ...]]],
) -> ValidationError:
    return ValidationError.from_exception_data(
        "Interpreter output",
        [
            {
                "type": PydanticCustomError(code, _OUTPUT_ERRORS[code]),
                "loc": location,
                "input": None,
            }
            for code, location in issues
        ],
    )


def validation_feedback(error: ValidationError) -> str:
    """Use predefined instructions and allowlisted field names only."""
    details = {}
    for item in error.errors(
        include_input=False, include_context=False, include_url=False
    ):
        location = item["loc"]
        code = item["type"] if item["type"] in _MESSAGES else "invalid_output"
        field = location[0] if location and location[0] in _FIELDS else "output"
        if code == "extra_forbidden":
            field = (
                "time_expression"
                if len(location) > 1 and field == "time_expression"
                else "output"
            )
        elif (
            field == "time_expression"
            and len(location) > 1
            and location[-1] in _PERIOD_FIELDS
        ):
            # The domain period adds a union tag between the parent and the leaf.
            field += f".{location[-1]}"
        details[field, code] = f"{field} [{code}] {_MESSAGES.get(code, _FALLBACK)}"
        if len(details) == 4:
            break
    return " ".join(details.values()) or _FALLBACK
