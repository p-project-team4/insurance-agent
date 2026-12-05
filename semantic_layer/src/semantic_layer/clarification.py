"""Typed, non-executable dialogue context shared by semantic and graph adapters."""

import re
from collections.abc import Callable, Iterator
from typing import Self

from pydantic import Field

from .intent import IntentConditions, Model


class ClarificationPrompt(Model):
    message: str
    requires_input: bool = False
    options: list[str] = Field(default_factory=list)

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

    def policy_inputs(self, reply: str) -> Iterator[str]:
        # One view joins user fragments; the other includes clarification proposals.
        users = [self.original_question]
        conversation = [self.original_question]
        for turn in [
            *self.exchanges,
            ClarificationExchange(prompt=self.prompt, reply=reply),
        ]:
            users.append(turn.reply)
            conversation.extend([turn.prompt.message, *turn.prompt.options, turn.reply])
        yield " ".join(users)
        yield " ".join(conversation)
        # Check each field too: anchored rules can stop matching inside a longer text.
        yield from conversation

    def with_reply(
        self,
        reply: str,
        prompt: ClarificationPrompt,
        conditions: IntentConditions | None,
    ) -> Self:
        kind, selected = short_reply(reply, self)
        if kind == "unspecified" and prompt == self.prompt:
            return self
        answered = self.for_choice(reply).prompt
        exchanges = [
            *self.exchanges,
            ClarificationExchange(prompt=answered, reply=selected),
        ]
        return self.model_copy(
            update={
                "exchanges": exchanges,
                "prompt": prompt,
                "conditions": conditions if conditions is not None else self.conditions,
            }
        )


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
        if not pending or pending.prompt.requires_input or len(options) > 1:
            return "unspecified", question
        return "confirm", options[0] if options else question
    return None, question
