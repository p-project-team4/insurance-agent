import re
from collections.abc import Callable, Mapping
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
from .context import (
    ContextResolver,
    ResolvedContext,
    can_converge_clarify,
    merge_context,
)
from .grounding import CatalogGrounding
from .insurance_meaning import (
    accepts_scope,
    ask_payment_scope,
    blocks_scope_reset,
    payment_scope,
    pending_awaits_scope_consent,
    unsupported_request,
)
from .intent import (
    IntentConditions,
    InterpretedIntent,
    PersistedSlotOrigin,
    SlotName,
)
from .models import SemanticRequest, SemanticResult
from .output_errors import validation_feedback
from .processing import normalize, validate_handlers
from .prompt import build_prompt
from .wire import infer_pending_action, resolve_inherit_changed_updates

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


def _standalone_metric_question(
    question: str, pending: PendingClarification, grounding: CatalogGrounding
) -> bool:
    """Recognize a complete dated metric lookup, never a fragment or arbitrary suffix."""
    match = re.fullmatch(
        r"\s*\d{4}년\s*(?:\d{1,2}월\s*)?(?P<metric>.+?)"
        r"\s*(?:[은는]\s*[?？]|[을를]?\s*(?:조회해|알려)\s*(?:줘|주세요)[.?？]?)\s*",
        question,
    )
    if not match or not explicit_period(question):
        return False
    metric = grounding.exact_metric(match["metric"])
    if not metric or metric in pending.conditions.metrics:
        return False
    prior_texts = (
        pending.original_question,
        *(turn.reply for turn in pending.exchanges),
        pending.prompt.message,
        *pending.prompt.options,
    )
    return not any(grounding.mentions_metric(metric, text) for text in prior_texts)


def _clarify_period(conditions: IntentConditions) -> SemanticResult:
    origins = dict(conditions.origins)
    origins.pop("time_expression", None)
    return SemanticResult(
        status="CLARIFY",
        clarification="조회할 기간을 연도 또는 시작월과 종료월로 지정해 주세요.",
        requires_input=True,
        pending_conditions=conditions.model_copy(
            update={"time_expression": None, "origins": origins}
        ),
    )


def _clarify_metric(conditions: IntentConditions) -> SemanticResult:
    origins = dict(conditions.origins)
    origins.pop("metrics", None)
    return SemanticResult(
        status="CLARIFY",
        clarification="조회할 지표를 지정해 주세요.",
        requires_input=True,
        pending_conditions=conditions.model_copy(
            update={
                "metrics": [],
                "origins": origins,
                "needs_metric_confirmation": True,
            }
        ),
    )


def _prepare_context(
    request: SemanticRequest,
    intent: InterpretedIntent,
    kind: str | None,
    evidence: str,
    grounding: CatalogGrounding,
    *,
    today: date,
    previous_origins: Mapping[SlotName, PersistedSlotOrigin] | None = None,
) -> tuple[SemanticRequest, InterpretedIntent, ResolvedContext] | SemanticResult:
    pending = request.pending_clarification
    if pending and _UNSPECIFIED_TARGET_CHANGE.search(pending.original_question):
        return SemanticResult(
            status="CLARIFY",
            requires_input=True,
            clarification="조회하려는 조사 대상을 화면에서 지정해 주세요.",
        )
    scope_needed = False
    scope_consented = False
    if grounding.insurance:
        reason = unsupported_request(evidence)
        if pending and not reason:
            # Older checkpoints could have retained an unsupported original request.
            reason = unsupported_request(pending.original_question)
        if reason:
            return SemanticResult(status="ABSTAIN", reason=reason)
        prior_waiting_scope = pending is not None and pending_awaits_scope_consent(
            pending
        )
        chose_other = bool(
            pending
            and intent.metrics
            and "paid_amount_sum" not in intent.metrics
            and grounding.supports("metrics", intent.metrics, evidence)
        )
        request, intent, scope_needed = payment_scope(
            request, intent, evidence, chose_other_metric=chose_other
        )
        scope_consented = bool(
            prior_waiting_scope
            and not scope_needed
            and pending is not None
            and accepts_scope(pending.prompt, evidence)
        )

    resolver = ContextResolver(grounding)
    base = resolver.build_base(request, previous_origins=previous_origins)
    effective_intent = (
        intent.model_copy(update={"status": "CLARIFY"})
        if scope_needed and not pending
        else intent
    )
    patch = resolver.extract_patch(
        request,
        effective_intent,
        base,
        kind=kind,
        evidence=evidence,
        today=today,
        scope_consented=scope_consented,
    )
    resolved = merge_context(base, patch)

    if scope_needed:
        snapshot = resolved.to_pending_conditions(always_return=True)
        return ask_payment_scope(intent, snapshot)

    if patch.invalid_change:
        return SemanticResult(
            status="CLARIFY",
            clarification="변경할 조회 조건을 지정해 주세요.",
            requires_input=True,
            pending_conditions=pending.conditions if pending else None,
        )
    if patch.period_contradiction:
        return SemanticResult(
            status="RETRY",
            reason="질문에 명시된 기간과 해석된 기간이 일치하지 않습니다. "
            "올해·작년·이번 달은 직접 달력 날짜를 계산하지 말고 this_year·last_year·this_month 심볼로, "
            "최근 N개월은 recent_months로, 명시 기간은 질문 그대로 반영해 주세요.",
        )
    if patch.clarify_period:
        return _clarify_period(resolved.to_pending_conditions(always_return=True))
    if patch.unconfirmed_metric:
        result = _clarify_metric(resolved.to_pending_conditions(always_return=True))
        if intent.status == "CLARIFY":
            return result.model_copy(
                update={
                    "clarification": intent.clarification,
                    "clarify_options": grounding.display_clarify_options(
                        intent.clarify_options
                    ),
                    "requires_input": intent.requires_input,
                }
            )
        return result
    if patch.missing_inherit:
        message = (
            "이어받을 조건이 없습니다. 해당 조회 조건을 지정해 주세요."
            if pending
            else "이어받을 조건이 없습니다. 조회 조건을 지정해 주세요."
        )
        return SemanticResult(
            status="CLARIFY",
            clarification=message,
            requires_input=True,
            pending_conditions=resolved.to_pending_conditions(
                always_return=bool(pending)
            ),
        )
    if intent.status == "RESOLVED" and resolved.ambiguous:
        return SemanticResult(
            status="CLARIFY",
            clarification="조회할 조건을 다시 지정해 주세요.",
            requires_input=True,
            pending_conditions=resolved.to_pending_conditions(always_return=True),
        )
    # Unified, strictly gated CLARIFY -> RESOLVED convergence (C5.T3, C1.T3, D1, D3).
    # Promoted intents still run full applied_rules validation and catalog normalization.
    if can_converge_clarify(
        request,
        intent,
        base,
        patch,
        resolved,
        grounding,
        evidence=evidence,
        scope_needed=scope_needed,
        today=today,
    ):
        intent = intent.model_copy(
            update={
                "status": "RESOLVED",
                "clarification": None,
                "clarify_options": [],
                "requires_input": False,
            }
        )
    return request, intent, resolved


def redact_target_mentions(text: str, target_id: str) -> str:
    text = _TARGET_MENTION.sub("선택한 조사 대상", text)
    if not target_id:
        return text
    escaped = re.escape(target_id)
    text = re.sub(
        r"(?<![A-Za-z0-9_-])"
        + escaped
        + r"(가|이|의|를|을|에게|는|은)(?=\s|[.,:;!?)\]}\"']|$)",
        lambda m: (
            "선택한 조사 대상" + {"가": "이", "를": "을", "는": "은"}.get(m[1], m[1])
        ),
        text,
    )
    return re.sub(
        r"(?<![A-Za-z0-9_-])" + escaped + r"(?=\s|[.,:;!?)\]}\"']|$)",
        "선택한 조사 대상",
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
    previous_origins: Mapping[SlotName, PersistedSlotOrigin] | None = None,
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
        previous_origins = None

    catalog = load_catalog(catalog_dir)
    grounding = CatalogGrounding(catalog)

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
        and _standalone_metric_question(request.question, pending, grounding)
    ):
        return start_new_question()
    prompt = CatalogPrompt(build_prompt(catalog), catalog_dir)
    try:
        raw_output = interpreter(prompt, request.model_dump_json())
        if not pending and request.previous_ir is not None:
            candidate_intent = (
                raw_output
                if isinstance(raw_output, InterpretedIntent)
                else InterpretedIntent.model_validate(raw_output)
            )
            overlap_updates = resolve_inherit_changed_updates(
                candidate_intent,
                request.previous_ir,
                question=request.question,
                grounding=grounding,
            )
            if overlap_updates:
                raw_output = candidate_intent.model_copy(update=overlap_updates)
        intent = InterpretedIntent.validate_for_request(
            raw_output,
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
    if (
        pending
        and kind is None
        and intent.pending_action == "new_question"
        and not (
            grounding.insurance
            and blocks_scope_reset(
                pending,
                request.question,
                refers_to_basis=grounding.has_reference(
                    "time_dimension", request.question
                )
                and not grounding.has_reference("metrics", request.question),
            )
        )
    ):
        return start_new_question()
    evidence = (
        pending.user_evidence(request.question)[-1] if pending else request.question
    )
    if (
        pending
        and kind is None
        and intent.pending_action is None
        and intent.status in ("RESOLVED", "CLARIFY")
    ):
        inferred = infer_pending_action(pending, request.question, evidence, grounding)
        if inferred is not None:
            intent = intent.model_copy(update={"pending_action": inferred})
        else:
            return SemanticResult(
                status="RETRY",
                reason="현재 입력이 미결 질문의 답인지 새 질문인지 구분해 주세요.",
            )
    effective_today = today or date.today()
    resolved: ResolvedContext | None = None
    if intent.status in ("RESOLVED", "CLARIFY"):
        prepared = _prepare_context(
            request,
            intent,
            kind,
            evidence,
            grounding,
            today=effective_today,
            previous_origins=previous_origins,
        )
        if isinstance(prepared, SemanticResult):
            return prepared
        request, intent, resolved = prepared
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
            clarify_options=(
                grounding.display_clarify_options(intent.clarify_options)
                if intent.status == "CLARIFY"
                else intent.clarify_options
            ),
            requires_input=intent.requires_input,
            pending_conditions=(
                resolved.to_pending_conditions(always_return=bool(pending))
                if intent.status == "CLARIFY" and resolved is not None
                else None
            ),
            applied_rules=intent.applied_rules,
            semantic_rules=intent.applied_rules,
        )
    assert resolved is not None
    result = normalize(
        request,
        resolved.to_resolved_intent(intent),
        catalog,
        effective_today,
        legacy_demo_period=catalog_dir == BUNDLED_CATALOG,
        inherited_period=(resolved.origins.get("time_expression") == "inherited"),
    )
    if result.status == "CLARIFY":
        return result.model_copy(
            update={
                "pending_conditions": resolved.to_pending_conditions(
                    always_return=bool(pending)
                ),
                "requires_input": True,
            }
        )
    if result.status == "RESOLVED":
        clear_metric = (
            not pending
            and grounding.has_reference("metrics", evidence)
            and not grounding.supports("metrics", resolved.slots.metrics, evidence)
        )
        saved = resolved.to_pending_conditions(
            always_return=True, clear_metric_snapshot=clear_metric
        )
        assert saved is not None
        saved = saved.model_copy(update={"needs_payment_scope_consent": False})
        return result.model_copy(update={"pending_conditions": saved})
    return result
