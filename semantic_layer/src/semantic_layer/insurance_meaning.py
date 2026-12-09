"""Explicit conflicts with the insurance catalog's measures and monthly grain."""

import re
from unicodedata import normalize

from .clarification import ClarificationPrompt, PendingClarification, explicit_period
from .intent import IntentConditions, InterpretedIntent
from .models import SemanticRequest, SemanticResult


def compact(text: str) -> str:
    return "".join(normalize("NFKC", text).casefold().split())


PARTICLE = r"(?:은|는|이|가|을|를|도|으?로)?"
EXCLUSION = re.compile(PARTICLE + r"(?:말고|대신|아닌|아니고|아니라|빼|제외|해제|없이)")
ALTERNATIVE = re.compile(PARTICLE + r"(?:또는|혹은|아니면|이거나|[/／|])")

# Match a conflicting business concept as a whole, including its aggregate.
# An excluded concept does not veto the requested replacement.
_UNSUPPORTED_METRIC = re.compile(
    r"환수액|사기피해액|"
    r"(?:평균(?:보험금)?지급액|(?:보험금)?지급액(?:의)?평균)|"
    rf"(?:보험금)?지급(?:한)?{PARTICLE}(?:횟수|여부)|"
    rf"(?:부지급(?:된)?|지급조사이력[이가]?없는)(?:보험금)?청구{PARTICLE}(?:총|모두|전체)?(?:건수|몇건)"
)
# Preserve the left word boundary for a separated one-syllable modifier:
# "미 지급액" is unpaid, while the final syllable of "이미 지급액을" is unrelated.
_NET_OR_UNPAID = re.compile(r"(?:(?:순|미)(?=지급)|(?<![가-힣])(?:순|미)\s+)지급\s*액")
_PAYMENT_COUNT = re.compile(rf"보험금지급{PARTICLE}(?:건수|몇건)")
_DAILY = re.compile(r"(?:지급|사고발생)(?:기준)?일(?:별|단위)")
_RECEIPT = re.compile(
    r"수령액|(?:수령한|받은)(?:보험금|지급액|금액)|"
    r"(?:보험금|금액)[을를]?(?:직접)?수령|(?:본인)?통장에(?:실제)?들어온보험금"
)
SCOPE_PROPOSAL = "대상자 관련 청구 전체에 기록된 지급액 합계로 조회할까요?"
SCOPE_DESCRIPTION = (
    "조회 가능한 금액은 대상자 관련 청구 전체에 기록된 지급액 합계입니다."
)
_SCOPE = re.compile(
    r"(?:대상자(?:가|와)?)?관련(?:된)?청구(?:전체)?"
    r"(?:에기록된|의|에대한)(?:보험금)?지급액(?:의)?합계"
)
_SCOPE_END = (
    r"(?:기준)?(?:으?로)?(?:조회|집계)?(?:할까요|해주세요|해줘|하겠습니다)?[?.!？]?"
)
_AFFIRMATIVE_LEAD = re.compile(
    r"^(?:(?:네|예|응|그래|그래요|맞아|맞아요|좋아|좋아요|알겠습니다|알겠어요|동의합니다)"
    r"(?:[,.!]+\s*|\s+)){1,2}"
)


def _strip_affirmative_lead(text: str) -> str:
    return _AFFIRMATIVE_LEAD.sub("", normalize("NFKC", text).strip())


def is_scope_request(text: str) -> bool:
    return re.fullmatch(_SCOPE.pattern + _SCOPE_END, compact(text)) is not None


def _requested(pattern: re.Pattern, text: str) -> bool:
    return any(not EXCLUSION.match(text[m.end() :]) for m in pattern.finditer(text))


def personal_payment(text: str) -> bool:
    return _requested(_RECEIPT, compact(text))


def unsupported_metric(text: str) -> bool:
    raw = normalize("NFKC", text)
    return _requested(_UNSUPPORTED_METRIC, compact(raw)) or any(
        not EXCLUSION.match(compact(raw[m.end() :]))
        for m in _NET_OR_UNPAID.finditer(raw)
    )


def ambiguous_payment_count(text: str) -> bool:
    return _requested(_PAYMENT_COUNT, compact(text))


def daily_grain(text: str) -> bool:
    return _requested(_DAILY, compact(text))


def unsupported_request(text: str) -> str | None:
    if unsupported_metric(text):
        return "요청한 금액의 계산 방식 또는 청구 조건에 해당하는 지표를 제공하지 않습니다."
    if daily_grain(text):
        return "지급일별·사고 발생일별 집계는 지원하지 않습니다. 제공하는 시간 단위는 월입니다."
    return None


def accepts_scope(prompt: ClarificationPrompt, reply: str) -> bool:
    """A scoped restatement or an assent tied to a single scoped proposal."""
    if is_scope_request(reply) or is_scope_request(_strip_affirmative_lead(reply)):
        return True
    proposal = prompt.proposal()
    if not proposal or not is_scope_request(proposal):
        return False
    text = compact(_strip_affirmative_lead(reply))
    return bool(
        re.fullmatch(
            r"(?:그(?:기준으로|범위로)(?:(?:조회|집계)해주세요)?|그(?:기준으로|범위로)(?:기간은)?(?:[0-9]{4}년|[0-9]{1,2}월)(?:만|,월구분없이)?|"
            r"(?:[0-9]{4}년)?지급액합계를조회해(?:줘|주세요))[.!?]?",
            text,
        )
    )


def pending_awaits_scope_consent(pending: PendingClarification | None) -> bool:
    if not pending:
        return False
    waiting = pending.conditions.needs_payment_scope_consent
    if waiting is None:
        # Read checkpoints created before the consent flag existed as well.
        waiting = personal_payment(pending.original_question)
        for turn in pending.exchanges:
            if personal_payment(turn.reply):
                waiting = True
            elif accepts_scope(turn.prompt, turn.reply):
                waiting = False
    return bool(waiting)


def needs_scope_consent(
    pending: PendingClarification | None, question: str, evidence: str
) -> bool:
    if personal_payment(question):
        return True
    if not pending:
        return False
    return pending_awaits_scope_consent(pending) and not accepts_scope(
        pending.prompt, evidence
    )


def payment_scope(
    request: SemanticRequest,
    intent: InterpretedIntent,
    evidence: str,
    *,
    chose_other_metric: bool,
) -> tuple[SemanticRequest, InterpretedIntent, bool]:
    pending = request.pending_clarification
    if pending and accepts_scope(pending.prompt, evidence):
        # A scoped agreement remains valid when a different slot needs clarification.
        conditions = pending.conditions.model_copy(
            update={"needs_payment_scope_consent": False}
        )
        pending = pending.model_copy(update={"conditions": conditions})
        request = request.model_copy(update={"pending_clarification": pending})
        if not intent.metrics:
            intent = intent.model_copy(update={"metrics": ["paid_amount_sum"]})
        return request, intent, False
    waiting = needs_scope_consent(pending, request.question, evidence)
    if (
        not waiting
        and intent.status == "CLARIFY"
        and "payment_attribution_scope" in intent.applied_rules
    ):
        # The model can identify personal attribution in an unlisted paraphrase.
        prompt = ClarificationPrompt(
            message=intent.clarification,
            options=intent.clarify_options,
            requires_input=intent.requires_input,
        )
        waiting = is_scope_request(prompt.proposal() or "")
    return request, intent, waiting and not chose_other_metric


def blocks_scope_reset(
    pending: PendingClarification, question: str, *, refers_to_basis: bool
) -> bool:
    """A period or basis reply cannot release an outstanding scope question."""
    if accepts_scope(pending.prompt, question):
        return True
    if not needs_scope_consent(pending, question, question):
        return False
    text = compact(question)
    # A classification of new_question alone cannot turn a date fragment into
    # a fresh paid-amount query. Leave independent questions to the interpreter.
    fragment = re.sub(r"(?:조회|집계)?(?:해주세요|해줘|볼게요)[?.!？]?$", "", text)
    return refers_to_basis or bool(
        explicit_period(question)
        and re.fullmatch(
            r"(?:기간[은을]?)?[0-9년월부터까지~. -]+(?:으로|로|만)?", fragment
        )
    )


def ask_payment_scope(
    intent: InterpretedIntent, conditions: IntentConditions | None
) -> SemanticResult:
    # Keep a separate model question (e.g. a choice of basis) answerable.
    # Its answer settles only that question. A subsequent turn still needs consent.
    message = SCOPE_PROPOSAL
    options = []
    requires_input = False
    if intent.status == "CLARIFY":
        prompt = ClarificationPrompt(
            message=intent.clarification,
            options=intent.clarify_options,
            requires_input=intent.requires_input,
        )
        if is_scope_request(prompt.proposal() or ""):
            message = prompt.message
        elif prompt.options or prompt.requires_input:
            message = f"{SCOPE_DESCRIPTION} {prompt.message}"
        if message != SCOPE_PROPOSAL:
            options, requires_input = prompt.options, prompt.requires_input
    base_conditions = conditions or IntentConditions()
    origins = dict(base_conditions.origins)
    origins.pop("metrics", None)
    return SemanticResult(
        status="CLARIFY",
        clarification=message,
        clarify_options=options,
        requires_input=requires_input,
        pending_conditions=base_conditions.model_copy(
            update={
                "metrics": [],
                "origins": origins,
                "needs_metric_confirmation": True,
                "needs_payment_scope_consent": True,
            }
        ),
    )
