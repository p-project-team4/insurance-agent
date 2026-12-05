"""시스템마다 질문을 여러 번 실행하고 채점한다.

같은 질문도 실행마다 결과가 달라질 수 있어서 질문마다 repeats번 실행한다.
실행 한 번은 새 대화(session_id)로 시작하고, 후속 질문이면 setup의 질문을 먼저 묻는다.
시스템이 예외를 내면 그 실행은 ERROR로 기록하고 다음 실행으로 넘어간다.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence

from insurance_common import Status
from pydantic import BaseModel, ConfigDict

from eval_harness.models import Outcome, Question, System
from eval_harness.scoring import Score, score

# backend의 session_id 형식(영문, 숫자, 밑줄, 하이픈, 64자 이하)에 맞춘다.
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,12}$")


class RunResult(BaseModel):
    """실행 한 번의 채점 결과와 시스템이 돌려준 원래 결과."""

    model_config = ConfigDict(extra="forbid")

    score: Score
    outcome: Outcome


def _ask(system: System, session_id: str, question: Question, clock: Callable[[], float]):
    started = clock()
    try:
        for earlier in question.setup:
            system.ask(session_id, earlier, question.target)
        started = clock()  # 앞 질문에 걸린 시간은 빼고 잰다
        outcome = system.ask(session_id, question.question, question.target)
    except Exception as error:  # noqa: BLE001  한 번의 실패로 전체 평가가 멈추지 않게 한다
        # 오류 메시지에는 접속 정보가 섞일 수 있어서 종류만 남긴다.
        outcome = Outcome(status=Status.ERROR, detail={"error": type(error).__name__})
    if outcome.seconds == 0:
        outcome = outcome.model_copy(update={"seconds": round(clock() - started, 3)})
    return outcome


def run(
    systems: Sequence[System],
    questions: Sequence[Question],
    repeats: int = 3,
    clock: Callable[[], float] = time.perf_counter,
) -> list[RunResult]:
    if repeats < 1:
        raise ValueError("repeats는 1 이상이어야 합니다.")
    names = [system.name for system in systems]
    for name in names:
        if not _NAME.match(name):
            raise ValueError(f"시스템 이름은 영문, 숫자, 밑줄, 하이픈 12자 이하입니다: {name!r}")
    if len(set(names)) != len(names):
        raise ValueError("시스템 이름이 겹칩니다.")

    results: list[RunResult] = []
    for system in systems:
        for question in questions:
            for repeat in range(1, repeats + 1):
                session_id = f"{system.name}-{question.id}-r{repeat}"
                outcome = _ask(system, session_id, question, clock)
                results.append(
                    RunResult(score=score(system.name, question, repeat, outcome), outcome=outcome)
                )
    return results
