"""Typed, non-executable dialogue context shared by semantic and graph adapters."""

import re
from collections.abc import Callable, Iterator
from typing import Self

from pydantic import Field

from .intent import (
    CalendarMonth,
    CalendarYear,
    IntentConditions,
    Model,
    MonthRange,
    RecentMonths,
    RelativePeriod,
    TimeExpression,
)


class ClarificationPrompt(Model):
    message: str
    requires_input: bool = False
    options: list[str] = Field(default_factory=list)

    def proposal(self) -> str | None:
        if self.requires_input or len(self.options) > 1:
            return None
        if self.options:
            option = self.options[0]
            return (
                option
                if re.search(_VALUE, option)
                and not _OPEN_QUESTION.search(self.message)
                and not _OPEN_QUESTION.search(option)
                else None
            )
        sentences = [
            s.strip()
            for s in re.split(r"(?<=[.!?？])\s+|[\n]+", self.message)
            if s.strip()
        ]
        if not sentences or any("?" in s or "？" in s for s in sentences[:-1]):
            return None
        last = sentences[-1]
        return (
            last if _PROPOSAL.search(last) and not _OPEN_QUESTION.search(last) else None
        )

    def map_text(self, transform: Callable[[str], str]) -> Self:
        return ClarificationPrompt(
            requires_input=self.requires_input,
            message=transform(self.message),
            options=list(map(transform, self.options)),
        )


class ClarificationExchange(Model):
    prompt: ClarificationPrompt
    reply: str


class PendingClarification(Model):
    target_id: str
    original_question: str
    prompt: ClarificationPrompt
    exchanges: list[ClarificationExchange] = Field(default_factory=list)
    conditions: IntentConditions = Field(default_factory=IntentConditions)

    def map_text(self, transform: Callable[[str], str]) -> Self:
        return self.model_copy(
            update={
                "original_question": transform(self.original_question),
                "exchanges": [
                    ClarificationExchange(
                        prompt=e.prompt.map_text(transform), reply=transform(e.reply)
                    )
                    for e in self.exchanges
                ],
                "prompt": self.prompt.map_text(transform),
            }
        )

    def for_choice(self, reply: str) -> Self:
        """Only the selected proposal participates in interpretation and policy checks."""
        kind, selected = short_reply(reply, self)
        if kind == "choice":
            return self.model_copy(
                update={
                    "prompt": self.prompt.model_copy(update={"options": [selected]})
                }
            )
        return self

    def user_evidence(self, reply: str) -> list[str]:
        """Original request and effective user replies, in conversation order."""
        kind, selected = short_reply(reply, self)
        if kind == "confirm" and not self.prompt.options:
            selected = self.prompt.proposal()
        return [
            self.original_question,
            *(turn.reply for turn in self.exchanges),
            selected,
        ]

    def policy_inputs(self, reply: str) -> Iterator[str]:
        evidence = self.user_evidence(reply)
        yield from evidence
        yield " ".join(evidence)

    def with_reply(
        self,
        reply: str,
        prompt: ClarificationPrompt,
        conditions: IntentConditions | None,
    ) -> Self:
        kind, _ = short_reply(reply, self)
        if kind == "unspecified" and prompt == self.prompt:
            return self
        answered = self.for_choice(reply).prompt
        exchanges = [
            *self.exchanges,
            ClarificationExchange(prompt=answered, reply=self.user_evidence(reply)[-1]),
        ]
        return self.model_copy(
            update={
                "exchanges": exchanges,
                "prompt": prompt,
                "conditions": conditions if conditions is not None else self.conditions,
            }
        )


# A legacy producer may only supply a question. Accept an unambiguous proposal to
# use a named measure, role, date basis or literal period; otherwise ask for a value.
_VALUE = r"(?:건수|지급액|합계|피보험자|피해자|사고월|지급월|[0-9]{4}년|[0-9]{1,2}월)"
_PROPOSAL = re.compile(
    _VALUE
    + r"(?:\s*기준)?(?:으?로|을|를|만|가|이)?\s*(?:조회|집계|확인)?\s*(?:할까요|볼까요|맞나요|맞습니까|인가요)\s*[?？.]?$"
)
_OPEN_QUESTION = re.compile(
    r"어느|어떤|언제|무엇|뭐|몇|또는|아니면|혹은|중에서|중에|\s중\b|[/／|,·]|이?거나|[과와]\s"
)
_DATE = re.compile(
    r"(?<![0-9])([0-9]{4})(?:\s*년(?:\s*([0-9]{1,2})\s*월)?|[-.]([0-9]{2})(?![-.0-9]))"
)
_MONTH = re.compile(r"(?<![0-9])([0-9]{1,2})\s*월")
# Consume one supported period expression; remaining temporal operands, offsets
# or exclusions mean a date in it is not safe to use as the requested period.
_PERIOD_DETAIL = re.compile(
    r"부터|까지|이후|이전|이래|전후|상반기|하반기|분기|최근|작년|올해|지난|이번\s*달|"
    r"연초|연말|개월|(?:한|두|세|다음|지난|[0-9]+)\s*달|[~∼]|[0-9]\s*(?:년|월|일)"
)
_QUALIFIER = re.compile(
    r"아니(?!면)|아닌|아닙|아닐|말고|제외|빼|뺀|대신|다음\s*(?:월|해)|"
    r"(?:년|월|달|일)\s*(?:전|후|뒤|앞)(?![가-힣])|전년|전월|년\s*[초말]"
)
_ALTERNATIVE = re.compile(r"또는|혹은|이거나|아니면")
_METRIC_MENTION = re.compile(r"건수|몇\s*건|지급액|보험금|금액|합계")
_CALENDAR_PREFIX = re.compile(r"(?<!\w)지난\s*$")
_RELATIVE_PERIOD = re.compile(
    r"(?<!\w)(?:(?:최근|지난)\s*(?:(?P<months>[1-9][0-9]{0,3})\s*개월"
    r"|(?P<years>[1-9][0-9]{0,2})\s*년|(?P<half>반년))|올해|작년|이번\s*달)"
)


def explicit_period(
    text: str, prior: TimeExpression | None = None
) -> TimeExpression | None:
    """Extract a single grounded period, never an anchor of a qualified expression."""
    if _QUALIFIER.search(text):
        return None

    def qualified(before: int, after: int, *, calendar: bool = False) -> bool:
        prefix = text[:before]
        if calendar:
            prefix = _CALENDAR_PREFIX.sub("", prefix)
        remainder = prefix + " " + text[after:]
        if _DATE.search(remainder) or _PERIOD_DETAIL.search(remainder):
            return True
        operands = _ALTERNATIVE.split(remainder)
        # With one date, only alternatives with a named measure on each side
        # can be treated as unrelated to the period.
        return len(operands) > 1 and not all(
            _METRIC_MENTION.search(operand) and "기간" not in operand
            for operand in operands
        )

    if relative := _RELATIVE_PERIOD.search(text):
        if qualified(*relative.span()):
            return None
        if relative["months"]:
            return RecentMonths(kind="recent_months", value=int(relative["months"]))
        if relative["years"]:
            return RecentMonths(kind="recent_months", value=int(relative["years"]) * 12)
        if relative["half"]:
            return RecentMonths(kind="recent_months", value=6)
        kind = {"올해": "this_year", "작년": "last_year"}.get(relative[0], "this_month")
        return RelativePeriod(kind=kind)

    matches = list(_DATE.finditer(text))
    if len(matches) == 2 and re.fullmatch(
        r"\s*(?:부터|~|∼)\s*", text[matches[0].end() : matches[1].start()]
    ):
        bounds = []
        for match, default_month in zip(matches, (1, 12), strict=True):
            year, korean_month, iso_month = match.groups()
            month = int(korean_month or iso_month or default_month)
            if not int(year) or not 1 <= month <= 12:
                return None
            bounds.append(f"{year}-{month:02}")
        end = matches[1].end()
        suffix = re.match(r"\s*까지", text[end:])
        if suffix:
            end += suffix.end()
        if bounds[0] <= bounds[1] and not qualified(
            matches[0].start(), end, calendar=True
        ):
            return MonthRange(kind="range", start=bounds[0], end=bounds[1])
        return None
    if len(matches) > 1:
        return None
    if matches:
        if qualified(*matches[0].span(), calendar=True):
            return None
        year, korean_month, iso_month = matches[0].groups()
        month = korean_month or iso_month
        if not int(year):
            return None
        if not month:
            return CalendarYear(kind="year", year=int(year))
    elif isinstance(prior, CalendarYear) and (month_match := _MONTH.search(text)):
        if qualified(*month_match.span()):
            return None
        year, month = str(prior.year), month_match[1]
    else:
        return None
    if 1 <= int(month) <= 12:
        return CalendarMonth(kind="month", month=f"{year}-{int(month):02}")
    return None


def short_reply(question: str, pending: PendingClarification | None):
    """Return (kind, effective reply) for unambiguous dialogue controls only."""
    word = question.strip().rstrip(".!?").strip()
    if word in {
        "아니",
        "아니요",
        "아니오",
        "취소",
        "취소해줘",
        "취소해 줘",
        "취소할게요",
    }:
        return "cancel", question
    options = pending.prompt.options if pending else []
    if word in options:
        return "choice", word
    number = re.fullmatch(r"(?:선택지\s*)?([0-9]{1,3})\s*(?:번|번째)?", word)
    ordinal = {
        "첫 번째": 1,
        "첫번째": 1,
        "두 번째": 2,
        "두번째": 2,
        "세 번째": 3,
        "세번째": 3,
    }
    index = int(number[1]) if number else ordinal.get(word)
    if index is not None and (options or not pending):
        if 1 <= index <= len(options):
            return "choice", options[index - 1]
        return "unspecified", question
    if word in {"네", "예", "응", "그래", "맞아", "맞아요", "좋아요", "동의합니다"}:
        if not pending or not pending.prompt.proposal():
            return "unspecified", question
        return "confirm", options[0] if options else question
    return None, question
