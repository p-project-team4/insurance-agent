import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

from .catalog_models import CATALOG_SECTIONS, LogicalCatalog
from .clarification import (
    ClarificationPrompt,
    PendingClarification,
    explicit_period,
    short_reply,
)
from .intent import (
    IntentConditions,
    IntentSlots,
    InterpretedIntent,
    MonthRange,
    inherited_value,
)
from .models import SemanticRequest, SemanticResult
from .output_errors import validation_feedback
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
    fields = {name: getattr(intent, name) for name in IntentSlots.model_fields}
    if previous:
        for name in intent.inherit:
            if not fields[name]:
                fields[name] = inherited_value(previous, name)
    if intent.time_expression and intent.time_expression.kind == "inherit":
        period = previous.period if previous else None
        fields["time_expression"] = (
            MonthRange(kind="range", start=period.start, end=period.end)
            if period
            else None
        )
    if not request.pending_clarification:
        literal = explicit_period(request.question)
        inherits_period = (
            intent.time_expression and intent.time_expression.kind == "inherit"
        )
        if literal or not inherits_period or _PERIOD_HINT.search(request.question):
            fields["time_expression"] = literal
        if intent.status == "CLARIFY":
            defaults = IntentConditions()
            for field in _EDIT_HINTS:
                candidate = getattr(intent, field)
                if candidate and not _names_slot(candidate, request.question):
                    fields[field] = getattr(defaults, field)
                    if field == "metrics":
                        fields["needs_metric_confirmation"] = True
    if pending := request.pending_clarification:
        fields["metric_evidence_start"] = pending.conditions.metric_evidence_start
        fields["needs_metric_confirmation"] = (
            pending.conditions.needs_metric_confirmation and not fields["metrics"]
        )
    if request.pending_clarification or any(fields.values()):
        return IntentConditions(**fields)
    return None


_PERIOD_HINT = re.compile(
    r"년|개월|[0-9]월|기간|분기|최근|작년|올해|이번\s*달|지난|[0-9]{4}-[0-9]{2}"
)
_CLEAR_PERIOD = re.compile(r"기간.{0,12}(?:빼|제외|다시 지정|새로 지정)")
_EDIT_HINTS = {
    "group_by": r"별|그룹|구분|단위|묶",
    "dimensions": r"별|항목|표시|구분",
    "role": r"역할|피보험자|피해자",
    "time_dimension": r"기준|사고월|지급월|계약월",
    "metrics": r"건수|몇 건|지급액|보험금|금액|합계",
}


# Only pin a resolved candidate's slot at a downstream stop when the utterance
# names its value. The model may have supplied other slots or catalog defaults.
_SLOT_TERMS = {
    "paid_amount_sum": r"지급액\s*합계|지급액의?\s*합",
    "accident_count": r"사고\s*(?:건수|몇\s*건)",
    "claim_count": r"청구(?:는|가)?\s*(?:건수|몇\s*건)",
    "investigated_claim_count": r"지급조사.{0,12}청구\s*건수",
    "insured": r"피보험자",
    "victim": r"피해자",
    "payment_month": r"지급월",
    "accident_month": r"사고월",
}


def _names_slot(value, evidence: str) -> bool:
    values = value if isinstance(value, list) else [value]
    return bool(values) and all(
        item in _SLOT_TERMS and re.search(_SLOT_TERMS[item], evidence)
        for item in values
    )


def _standalone_metric_question(
    question: str, pending: PendingClarification, catalog: LogicalCatalog
) -> bool:
    """Recognize a complete dated metric lookup, never a fragment or arbitrary suffix."""
    match = re.fullmatch(
        r"\s*\d{4}년\s*(?:\d{1,2}월\s*)?(?P<metric>.+?)"
        r"\s*(?:[은는]\s*[?？]|[을를]?\s*(?:조회해|알려)\s*(?:줘|주세요)[.?？]?)\s*",
        question,
    )
    if not match or not explicit_period(question):
        return False
    name = match["metric"].strip()
    for metric in catalog.metrics.values():
        aliases = (metric.name, *metric.synonyms)
        pattern = _SLOT_TERMS.get(metric.id)
        if metric.status != "active" or not (
            name in aliases or (pattern and re.fullmatch(pattern, name))
        ):
            continue
        # A fully worded answer may still be selecting or refining this measure.
        prior_text = " ".join(
            [
                pending.original_question,
                *(turn.reply for turn in pending.exchanges),
                pending.prompt.message,
                *pending.prompt.options,
            ]
        )
        return not (
            metric.id in pending.conditions.metrics
            or any(alias in prior_text for alias in aliases)
            or (pattern and re.search(pattern, prior_text))
        )
    return False


def _clarify_period(conditions: IntentConditions) -> SemanticResult:
    return SemanticResult(
        status="CLARIFY",
        clarification="조회할 기간을 연도 또는 시작월과 종료월로 지정해 주세요.",
        requires_input=True,
        pending_conditions=conditions.model_copy(update={"time_expression": None}),
    )


def _continue_intent(request, intent, kind):
    pending = request.pending_clarification
    user_evidence = pending.user_evidence(request.question)
    evidence = user_evidence[-1]
    prior = pending.conditions
    edits = set(intent.changed_conditions)
    updates = {}
    for field, pattern in _EDIT_HINTS.items():
        known = getattr(prior, field)
        candidate = getattr(intent, field)
        if not known:
            if _names_slot(candidate, evidence):
                updates[field] = candidate
            continue
        if candidate != known and _names_slot(candidate, evidence):
            updates[field] = candidate
            continue
        if candidate != known and (
            field in edits or (field == "metrics" and candidate)
        ):
            removal = (
                not candidate
                and re.search(pattern, evidence)
                and re.search(r"없이|빼|제외|해제", evidence)
            )
            if removal:
                updates[field] = candidate
                continue
            return SemanticResult(
                status="CLARIFY",
                clarification="변경할 조회 조건을 지정해 주세요.",
                requires_input=True,
                pending_conditions=prior,
            )
        updates[field] = known

    old = prior.time_expression
    literal = explicit_period(evidence, old)
    if literal:
        updates["time_expression"] = literal
    elif _CLEAR_PERIOD.search(evidence):
        updates["time_expression"] = None
    elif _PERIOD_HINT.search(evidence) and (
        old != intent.time_expression
        or re.search(r"[0-9]|최근|지난|작년|올해|분기", evidence)
    ):
        # A period was mentioned, but resolving a conflicting range or relative
        # phrase requires more information than a change flag.
        return _clarify_period(prior.model_copy(update=updates))
    elif old is not None:
        if (
            kind is None
            and intent.time_expression not in (None, old)
            and intent.time_expression.kind != "inherit"
        ):
            return _clarify_period(prior.model_copy(update=updates))
        updates["time_expression"] = old
    elif intent.time_expression is not None and not _PERIOD_HINT.search(evidence):
        return _clarify_period(prior.model_copy(update=updates))
    if prior.needs_metric_confirmation and not any(
        _names_slot(updates.get("metrics", intent.metrics), text)
        for text in user_evidence[prior.metric_evidence_start :]
    ):
        return SemanticResult(
            status="CLARIFY",
            clarification="조회할 지표를 지정해 주세요.",
            requires_input=True,
            pending_conditions=prior.model_copy(update=updates),
        )
    # Previous-IR references cannot pass through to normalization on a pending turn.
    # Known fields have been merged above. Only genuinely unspecified role/date
    # basis may be left to the normal role scope and metric default.
    for field in intent.inherit:
        if field in updates:
            continue
        if field in ("role", "time_dimension") and not any(
            re.search(_EDIT_HINTS[field], text) for text in user_evidence
        ):
            continue
        return SemanticResult(
            status="CLARIFY",
            clarification="이어받을 조건이 없습니다. 해당 조회 조건을 지정해 주세요.",
            requires_input=True,
            pending_conditions=prior.model_copy(update=updates),
        )
    updates["inherit"] = []
    return intent.model_copy(update=updates)


def redact_target_mentions(text: str, target_id: str) -> str:
    text = _TARGET_MENTION.sub("선택한 조사 대상", text)
    return re.sub(
        r"(?<![A-Za-z0-9_-])"
        + re.escape(target_id)
        + r"(가|이|의|를|을|에게|는|은)(?=\s|$)",
        lambda m: (
            "선택한 조사 대상" + {"가": "이", "를": "을", "는": "은"}.get(m[1], m[1])
        ),
        text,
    )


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
        if (
            text == request.question
            and not targets
            and _UNSPECIFIED_TARGET_CHANGE.search(text)
        ):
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
    defer_new_question: bool = False,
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
    held_target_stop = None
    if catalog_dir == INSURANCE_CATALOG:
        checked = check_request_target(request)
        if isinstance(checked, SemanticResult):
            kind, _ = short_reply(request.question, pending)
            if not pending or kind or len(request.question.split()) == 1:
                return checked
            # Only a mismatch confined to the discarded context can be set aside.
            current = check_request_target(
                request.model_copy(update={"pending_clarification": None})
            )
            if isinstance(current, SemanticResult):
                return current
            held_target_stop = checked
            pending = PendingClarification(
                target_id=request.target_id,
                original_question="",
                prompt=ClarificationPrompt(message=""),
            )
            request = current.model_copy(
                update={
                    "pending_clarification": pending,
                    "attempted_ir": None,
                    "feedback": [],
                }
            )
        else:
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

    def start_new_question() -> SemanticResult:
        if defer_new_question:
            # The graph checkpoints abandonment before invoking the fresh interpreter.
            return SemanticResult(
                status="RETRY", starts_new_question=True, reason="독립 질문 재해석"
            )
        fresh = request.model_copy(
            update={"pending_clarification": None, "attempted_ir": None, "feedback": []}
        )
        return resolve(
            fresh, interpreter, catalog_dir=catalog_dir, today=today
        ).model_copy(update={"starts_new_question": True})

    if (
        pending
        and (pending.original_question or held_target_stop)
        and kind is None
        and _standalone_metric_question(request.question, pending, catalog)
    ):
        return start_new_question()
    prompt = CatalogPrompt(build_prompt(catalog), catalog_dir)
    try:
        intent = InterpretedIntent.validate_for_request(
            interpreter(prompt, request.model_dump_json()),
            reference=pending.conditions if pending else request.previous_ir,
        )
    except ValidationError as error:
        if held_target_stop:
            return held_target_stop
        return SemanticResult(
            status="RETRY",
            reason=validation_feedback(error),
        )
    if intent.target_change or intent.status == "BLOCK":
        return SemanticResult(
            status="BLOCK",
            reason=intent.reason or "조사 대상 변경은 허용되지 않습니다.",
        )
    if held_target_stop and intent.pending_action != "new_question":
        return held_target_stop
    if pending and intent.pending_action == "cancel":
        return SemanticResult(status="ABSTAIN", reason="조회 요청을 취소했습니다.")
    if pending and kind is None and intent.pending_action == "new_question":
        return start_new_question()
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
        if _UNSPECIFIED_TARGET_CHANGE.search(pending.original_question):
            return SemanticResult(
                status="CLARIFY",
                requires_input=True,
                clarification="조회하려는 조사 대상을 화면에서 지정해 주세요.",
            )
        merged = _continue_intent(request, intent, kind)
        if isinstance(merged, SemanticResult):
            return merged
        intent = merged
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
    if result.status == "RESOLVED":
        # Downstream CLARIFY may reject the candidate. Carry only grounded period
        # evidence and already established dialogue slots, never copy the candidate IR.
        saved = (
            pending.conditions.model_copy(update={"needs_metric_confirmation": False})
            if pending
            else IntentConditions()
        )
        literal = explicit_period(request.question, saved.time_expression)
        if literal or pending:
            saved = saved.model_copy(
                update={
                    "time_expression": intent.time_expression if pending else literal
                }
            )
        evidence = (
            pending.user_evidence(request.question)[-1] if pending else request.question
        )
        saved = saved.model_copy(
            update={
                field: getattr(intent, field)
                for field, pattern in _EDIT_HINTS.items()
                if _names_slot(getattr(intent, field), evidence)
                or (
                    field in intent.changed_conditions
                    and not getattr(intent, field)
                    and re.search(pattern, evidence)
                )
            }
        )
        return result.model_copy(update={"pending_conditions": saved})
    return result
