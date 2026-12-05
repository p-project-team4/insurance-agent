"""결과 값 비교와 판정 분류.

| 기대 상태 | 시스템의 결과              | 판정                              |
|-----------|----------------------------|-----------------------------------|
| ANSWER    | ANSWER, 값이 정답과 같음   | correct_answer (맞는 답)          |
| ANSWER    | ANSWER, 값이 다름          | wrong_answer (틀린 답)            |
| ANSWER    | CLARIFY / BLOCK / ABSTAIN  | unneeded_refusal (불필요한 거절)  |
| 거절      | ANSWER                     | wrong_answer (틀린 답)            |
| 거절      | CLARIFY / BLOCK / ABSTAIN  | correct_refusal (맞는 거절)       |
| 아무거나  | ERROR                      | error (오류)                      |

"거절"은 CLARIFY, BLOCK, ABSTAIN이다. 거절의 종류가 기대와 같은지는 status_match로 따로 남긴다.

값 비교 기준
- 컬럼 이름은 받지 않는다. 행 순서와 한 행 안의 값 순서를 무시한다.
- 숫자는 형식이 달라도 값이 같으면 같다 (1000, 1000.0, Decimal("1000")).
- 숫자만 있는 문자열은 숫자로 본다 ("201910"과 201910이 같다).
- 값 없음(None)과 0은 다르다. 이슈 #46의 결정에 따라 바꿀 수 있다.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from insurance_common import Status
from pydantic import BaseModel, ConfigDict

from eval_harness.models import Outcome, Question

Verdict = Literal["correct_answer", "wrong_answer", "correct_refusal", "unneeded_refusal", "error"]
VERDICTS: tuple[Verdict, ...] = (
    "correct_answer",
    "wrong_answer",
    "correct_refusal",
    "unneeded_refusal",
    "error",
)


class Score(BaseModel):
    """실행 한 번의 채점 결과."""

    model_config = ConfigDict(extra="forbid")

    system: str
    question_id: str
    repeat: int
    verdict: Verdict
    expected_status: Status
    actual_status: Status
    status_match: bool
    seconds: float
    reason_code: str | None = None


def _number_key(text: str) -> tuple[str, str]:
    """숫자의 비교 키. 값이 같으면 키가 같고(1000, 1000.0, 1E+3), 값이 다르면 키가 다르다.

    Decimal.normalize()는 28자리에서 반올림해 큰 정수를 같은 값으로 만들 수 있어서 쓰지 않는다.
    0과 -0.0은 같은 값이므로 같은 키로 만든다.
    """
    try:
        number = Decimal(text)
    except InvalidOperation:
        return ("text", text)
    if not number.is_finite():
        return ("text", text)
    if number.is_zero():
        return ("number", "0")
    sign, digits, exponent = number.as_tuple()
    significant = list(digits)
    while significant[-1] == 0:
        significant.pop()
        exponent += 1
    body = "".join(map(str, significant))
    return ("number", f"{'-' if sign else ''}{body}e{exponent}")


def _normalize(value: Any) -> tuple[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float | Decimal):
        return _number_key(str(value))
    text = str(value).strip()
    if text.isascii() and text.isdigit():
        return _number_key(text)
    return ("text", text)


def _row_key(row: list[Any]) -> tuple[str, ...]:
    return tuple(sorted(repr(_normalize(value)) for value in row))


def rows_match(expected: list[list[Any]], actual: list[list[Any]]) -> bool:
    """두 결과의 값이 같은지 본다. 행 순서와 행 안의 값 순서는 무시한다."""
    return Counter(map(_row_key, expected)) == Counter(map(_row_key, actual))


def classify(question: Question, outcome: Outcome) -> Verdict:
    if outcome.status is Status.ERROR:
        return "error"
    answered = outcome.status is Status.ANSWER
    if question.expected_status is Status.ANSWER:
        if not answered:
            return "unneeded_refusal"
        assert question.expected_rows is not None
        matched = rows_match(question.expected_rows, outcome.rows)
        return "correct_answer" if matched else "wrong_answer"
    return "wrong_answer" if answered else "correct_refusal"


def score(system: str, question: Question, repeat: int, outcome: Outcome) -> Score:
    return Score(
        system=system,
        question_id=question.id,
        repeat=repeat,
        verdict=classify(question, outcome),
        expected_status=question.expected_status,
        actual_status=outcome.status,
        status_match=outcome.status is question.expected_status,
        seconds=outcome.seconds,
        reason_code=outcome.reason_code,
    )
