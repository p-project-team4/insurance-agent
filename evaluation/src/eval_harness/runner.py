"""시스템마다 질문을 여러 번 실행하고 채점한다.

같은 질문도 실행마다 결과가 달라질 수 있어서 질문마다 repeats번 실행한다.
실행 한 번은 새 대화(session_id)로 시작하고, 후속 질문이면 setup의 질문을 먼저 묻는다.
session_id에는 run 호출마다 다른 run_id가 들어가서, 같은 시스템 객체로 run을 다시 불러도
이전 대화를 이어받지 않는다.
시스템이 예외를 내면 그 실행은 ERROR로 기록하고 다음 실행으로 넘어간다. 앞 질문(setup)이
ERROR로 끝나도 그 실행은 ERROR다 (맥락 없이 후속 질문을 묻지 않는다).
"""

from __future__ import annotations

import re
import secrets
import time
from collections.abc import Callable, Sequence

from insurance_common import Status
from pydantic import BaseModel, ConfigDict, Field

from eval_harness.models import Outcome, Question, System
from eval_harness.scoring import Score, score

# backend의 session_id 형식(영문, 숫자, 밑줄, 하이픈, 64자 이하)에 맞춘다.
# 시스템 이름 12 + run_id 8 + 질문 id 32 + 반복 번호 3 + 구분 문자 4 = 최대 59자
# 시스템 이름과 run_id에는 하이픈을 쓰지 않는다. session_id를 "-"로 나누면 앞의 두 칸이 항상
# 시스템 이름과 run_id여서, 서로 다른 (시스템, 질문, 반복)이 같은 session_id가 되지 않는다.
# 검사는 fullmatch로 한다. match와 $는 끝에 줄바꿈이 붙은 값도 통과시킨다.
_NAME = re.compile(r"[A-Za-z0-9_]{1,12}")
_RUN_ID = re.compile(r"[A-Za-z0-9]{1,8}")
MAX_REPEATS = 999


def session_id_for(system: str, run_id: str, question_id: str, repeat: int) -> str:
    return f"{system}-{run_id}-{question_id}-r{repeat}"


def question_id_of(session_id: str) -> str:
    """run이 만든 session_id에서 질문 id를 꺼낸다.

    시스템 이름과 run_id에는 하이픈이 없으므로 앞의 두 칸을 떼고, 끝의 반복 번호(-r숫자)를 뗀다.
    질문마다 다르게 동작해야 하는 시스템(오류 주입)이 지금 어느 질문인지 알 때 쓴다.
    """
    _, _, rest = session_id.split("-", 2)
    question_id, _, _ = rest.rpartition("-r")
    return question_id


class RunResult(BaseModel):
    """실행 한 번의 채점 결과와 시스템이 돌려준 원래 결과."""

    model_config = ConfigDict(extra="forbid")

    score: Score
    outcome: Outcome
    # 후속 질문이면 앞 질문들이 어떤 상태로 끝났는지. 앞 질문이 답(ANSWER)으로 끝나지 않았으면
    # 후속 질문은 이어받을 조건 없이 물은 것이라, 결과를 볼 때 구분할 수 있게 남긴다.
    setup_statuses: list[Status] = Field(default_factory=list)


def _ask(
    system: System, session_id: str, question: Question, clock: Callable[[], float]
) -> tuple[Outcome, list[Status]]:
    started = clock()
    setup_statuses: list[Status] = []
    try:
        for earlier in question.setup:
            before = system.ask(session_id, earlier, question.target)
            setup_statuses.append(before.status)
            if before.status is Status.ERROR:
                # 앞 질문이 실패했으면 후속 질문은 맥락 없이 묻게 된다. 묻지 않고 오류로 남긴다.
                detail = {**before.detail, "failed_at": "setup"}
                failed = before.model_copy(
                    update={"detail": detail, "seconds": round(clock() - started, 3)}
                )
                return failed, setup_statuses
        started = clock()  # 앞 질문에 걸린 시간은 빼고 잰다
        outcome = system.ask(session_id, question.question, question.target)
    except Exception as error:  # noqa: BLE001  한 번의 실패로 전체 평가가 멈추지 않게 한다
        # 오류 메시지에는 접속 정보가 섞일 수 있어서 종류만 남긴다.
        outcome = Outcome(status=Status.ERROR, detail={"error": type(error).__name__})
    if outcome.seconds == 0:
        outcome = outcome.model_copy(update={"seconds": round(clock() - started, 3)})
    return outcome, setup_statuses


def run(
    systems: Sequence[System],
    questions: Sequence[Question],
    repeats: int = 3,
    clock: Callable[[], float] = time.perf_counter,
    run_id: str | None = None,
    on_result: Callable[[RunResult], None] | None = None,
) -> list[RunResult]:
    """run_id를 주지 않으면 호출마다 새로 만든다. 같은 run_id를 다시 쓰면 대화가 이어질 수 있다.

    on_result를 주면 실행 한 번이 끝날 때마다 부른다 (진행 상황 표시용).
    """
    if not 1 <= repeats <= MAX_REPEATS:
        raise ValueError(f"repeats는 1 이상 {MAX_REPEATS} 이하여야 합니다.")
    run_id = secrets.token_hex(3) if run_id is None else run_id
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError(f"run_id는 영문과 숫자 8자 이하입니다: {run_id!r}")
    names = [system.name for system in systems]
    for name in names:
        if not _NAME.fullmatch(name):
            raise ValueError(f"시스템 이름은 영문, 숫자, 밑줄 12자 이하입니다: {name!r}")
    if len(set(names)) != len(names):
        raise ValueError("시스템 이름이 겹칩니다.")

    results: list[RunResult] = []
    for system in systems:
        for question in questions:
            for repeat in range(1, repeats + 1):
                session_id = session_id_for(system.name, run_id, question.id, repeat)
                outcome, setup_statuses = _ask(system, session_id, question, clock)
                result = RunResult(
                    score=score(system.name, question, repeat, outcome),
                    outcome=outcome,
                    setup_statuses=setup_statuses,
                )
                results.append(result)
                if on_result is not None:
                    on_result(result)
    return results
