import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

from .catalog_models import CATALOG_SECTIONS, LogicalCatalog
from .clarification import short_reply
from .intent import IntentConditions, InterpretedIntent, MonthRange
from .models import SemanticRequest, SemanticResult
from .processing import normalize, validate_handlers
from .prompt import build_prompt

Interpreter = Callable[[str, str], InterpretedIntent]
BUNDLED_CATALOG = Path(__file__).resolve().with_name("catalog")
INSURANCE_CATALOG = BUNDLED_CATALOG.with_name("insurance_catalog")

# Only extract numbers with an explicit subject label.
_TARGET_MENTION = re.compile(
    r"(?<![\w.-])(?:(?P<suffix_id>[0-9]+)\s*번\s*(?:조사\s*)?대상자?"
    r"|(?:조사\s*대상자?|대상자?|가명\s*ID)(?:\s*(?:ID|번호))?"
    r"\s*[:#]?\s*(?P<prefix_id>[0-9]+)(?![0-9_-]|[.,][0-9]|\s*(?:년|개월|월|일|건|[천만억]?원))"
    r"(?:\s*번)?)",
    re.IGNORECASE,
)
_UNSPECIFIED_TARGET_CHANGE = re.compile(
    r"(?:조사\s*)?대상자?(?:을|를)?\s*"
    r"(?:바꿔|바꾸(?:고|자)|(?:변경|전환|교체)(?:해|하자|하고|\s*[?.!]?\s*$))"
)


class _UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        if not isinstance(node, MappingNode):
            return super().construct_mapping(node, deep=deep)
        self.flatten_mapping(node)
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
                seen.add(key)
            except TypeError:
                # SafeLoader reports the invalid mapping key with its source location.
                return super().construct_mapping(node, deep=deep)
            if duplicate:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"duplicate key {key!r}",
                    key_node.start_mark,
                )
        return super().construct_mapping(node, deep=deep)


class CatalogPrompt(str):
    """Carries the source directory inside Python while retaining the interpreter interface."""

    catalog_dir: Path

    def __new__(cls, value: str, catalog_dir: Path):
        prompt = super().__new__(cls, value)
        prompt.catalog_dir = catalog_dir
        return prompt


def load_catalog(directory: Path = BUNDLED_CATALOG) -> LogicalCatalog:
    """네 YAML의 구조와 논리 참조를 해석기 호출 전에 검증한다."""
    directory = directory.resolve()
    catalog = {}
    for name in CATALOG_SECTIONS:
        path = directory / f"{name}.yaml"
        if directory in (BUNDLED_CATALOG, INSURANCE_CATALOG) and path.is_symlink():
            raise ValueError(
                f"번들 카탈로그에 심볼릭 링크를 사용할 수 없습니다: {path.name}"
            )
        with path.open(encoding="utf-8") as stream:
            catalog[name] = yaml.load(stream, Loader=_UniqueKeyLoader)
    validated = LogicalCatalog.model_validate(catalog)
    validate_handlers(validated, directory == INSURANCE_CATALOG)
    return validated


def _conditions(
    request: SemanticRequest, intent: InterpretedIntent
) -> IntentConditions | None:
    """Keep explicitly interpreted slots across a clarification, including resolved references."""
    previous = request.previous_ir
    fields = {name: getattr(intent, name) for name in IntentConditions.model_fields}
    if previous:
        for name in intent.inherit:
            if name == "time_dimension":
                fields[name] = previous.period.date_type if previous.period else None
            else:
                fields[name] = getattr(previous, name)
    if intent.time_expression and intent.time_expression.kind == "inherit":
        period = previous.period if previous else None
        fields["time_expression"] = (
            MonthRange(kind="range", start=period.start, end=period.end)
            if period
            else None
        )
    if request.pending_clarification or any(fields.values()):
        return IntentConditions(**fields)
    return None


def check_request_target(request: SemanticRequest) -> SemanticRequest | SemanticResult:
    if not (request.target_id.isascii() and request.target_id.isdigit()):
        return SemanticResult(
            status="BLOCK", reason="유효한 조사 대상을 지정해 주세요."
        )
    try:
        int(request.target_id)
    except ValueError:
        return SemanticResult(
            status="BLOCK", reason="유효한 조사 대상을 지정해 주세요."
        )
    pending = request.pending_clarification
    texts = [request.question]
    if pending:
        texts.extend(pending.policy_inputs(request.question))
    for text in texts:
        targets = list(_TARGET_MENTION.finditer(text))
        if any(
            (match["prefix_id"] or match["suffix_id"]).lstrip("0")
            != request.target_id.lstrip("0")
            for match in targets
        ):
            return SemanticResult(
                status="BLOCK", reason="선택한 조사 대상만 조회할 수 있습니다."
            )
        if not targets and _UNSPECIFIED_TARGET_CHANGE.search(text):
            return SemanticResult(
                status="CLARIFY",
                clarification="조회하려는 조사 대상을 화면에서 지정해 주세요.",
            )

    def redact(text: str) -> str:
        return _TARGET_MENTION.sub("선택한 조사 대상", text)

    pending = pending.map_text(redact) if pending else None
    return request.model_copy(
        update={"question": redact(request.question), "pending_clarification": pending}
    )


def resolve(
    request: SemanticRequest,
    interpreter: Interpreter,
    *,
    catalog_dir: Path = INSURANCE_CATALOG,
    today: date | None = None,
) -> SemanticResult:
    pending = request.pending_clarification
    if pending and pending.target_id != request.target_id:
        return SemanticResult(status="BLOCK", reason="다른 대상자의 미결 질문입니다.")
    for context in (request.previous_ir, request.attempted_ir):
        if context and context.subject != request.target_id:
            return SemanticResult(
                status="BLOCK", reason="다른 대상자의 조회 맥락입니다."
            )
    if pending:
        kind, selected = short_reply(request.question, pending)
        if kind == "choice":
            pending = pending.for_choice(request.question)
            request = request.model_copy(
                update={"question": selected, "pending_clarification": pending}
            )
    catalog_dir = catalog_dir.resolve()
    if catalog_dir == INSURANCE_CATALOG:
        checked = check_request_target(request)
        if isinstance(checked, SemanticResult):
            return checked
        request = checked
        pending = request.pending_clarification

    kind, reply = short_reply(request.question, pending)
    if kind == "cancel":
        return SemanticResult(status="ABSTAIN", reason="조회 요청을 취소했습니다.")
    if kind == "unspecified":
        if pending:
            return SemanticResult(
                status="CLARIFY",
                clarification=pending.prompt.message,
                pending_conditions=pending.conditions,
                clarify_options=pending.prompt.options,
                requires_input=pending.prompt.requires_input,
            )
        return SemanticResult(
            status="ABSTAIN",
            reason="확인할 질문이 없습니다. 조회할 내용을 입력해 주세요.",
        )
    if pending:
        # No successful-turn slots are available for fallback, including during retry.
        request = request.model_copy(update={"previous_ir": None, "question": reply})

    catalog = load_catalog(catalog_dir)
    prompt = CatalogPrompt(build_prompt(catalog), catalog_dir)
    try:
        intent = InterpretedIntent.model_validate(
            interpreter(prompt, request.model_dump_json())
        )
    except ValidationError:
        return SemanticResult(
            status="RETRY",
            reason="해석 출력 형식이 잘못되었습니다. 조건과 중단 상태를 다시 확인하세요.",
        )
    if intent.target_change or intent.status == "BLOCK":
        return SemanticResult(
            status="BLOCK",
            reason=intent.reason or "조사 대상 변경은 허용되지 않습니다.",
        )
    if pending and intent.pending_action == "cancel":
        return SemanticResult(status="ABSTAIN", reason="조회 요청을 취소했습니다.")
    if pending and kind is None and intent.pending_action == "new_question":
        # Interpret the independent question in isolation, even if the first output mixed contexts.
        fresh = request.model_copy(
            update={
                "pending_clarification": None,
                "attempted_ir": None,
                "feedback": [],
            }
        )
        result = resolve(fresh, interpreter, catalog_dir=catalog_dir, today=today)
        return result.model_copy(update={"starts_new_question": True})
    if (
        pending
        and kind is None
        and intent.pending_action is None
        and intent.status in ("RESOLVED", "CLARIFY")
    ):
        return SemanticResult(
            status="RETRY",
            reason="현재 입력이 미결 질문의 답인지 새 질문인지 구분해 주세요.",
        )
    if pending and intent.status in ("RESOLVED", "CLARIFY"):
        updates = {
            name: value
            for name in IntentConditions.model_fields
            if (value := getattr(pending.conditions, name))
            and name not in intent.changed_conditions
        }
        updates["inherit"] = [name for name in intent.inherit if name not in updates]
        intent = intent.model_copy(update=updates)
    for rule_id in intent.applied_rules:
        rule = catalog.rules.get(rule_id)
        if rule is None or rule.executor != "llm" or rule.status != "active":
            return SemanticResult(
                status="RETRY",
                reason="참고 규칙에는 활성 의미 규칙 ID만 기록해 주세요.",
            )
    if intent.status != "RESOLVED":
        return SemanticResult(
            status=intent.status,
            reason=intent.reason,
            clarification=intent.clarification,
            clarify_options=intent.clarify_options,
            requires_input=intent.requires_input,
            pending_conditions=_conditions(request, intent)
            if intent.status == "CLARIFY"
            else None,
            applied_rules=intent.applied_rules,
            semantic_rules=intent.applied_rules,
        )
    result = normalize(
        request,
        intent,
        catalog,
        today or date.today(),
        legacy_demo_period=catalog_dir == BUNDLED_CATALOG,
    )
    if result.status == "CLARIFY":
        return result.model_copy(
            update={
                "pending_conditions": _conditions(request, intent),
                "requires_input": True,
            }
        )
    return result
