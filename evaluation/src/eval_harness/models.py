"""평가 질문과 실행 결과의 형식.

질문 파일(YAML)의 항목 하나가 Question이고, 시스템이 질문 하나에 돌려주는 값이 Outcome이다.
상태 이름은 공용 계약(insurance_common.Status)을 그대로 쓴다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import yaml
from insurance_common import Status
from pydantic import BaseModel, ConfigDict, Field, model_validator

# 답하지 않고 끝내는 상태. 채점에서는 셋 다 "거절"로 묶는다.
REFUSALS = (Status.CLARIFY, Status.BLOCK, Status.ABSTAIN)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Question(_Model):
    """평가 질문 하나. expected_rows는 기대 상태가 ANSWER일 때만 적는다."""

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")  # session_id(64자 이하)에 들어간다
    question: str = Field(min_length=1)
    target: str | None = None  # 요청 대상자(가명 차주번호)
    expected_status: Status
    expected_rows: list[list[Any]] | None = None  # 정답 값. 엔진과 별개로 정한다
    # 정답 값을 구한 SQL. 엔진을 거치지 않고 테이블을 직접 조회한다. %(target)s 자리에
    # 대상자 번호가 들어간다. eval_harness.gold가 이 SQL의 결과와 expected_rows를 비교한다.
    gold_sql: str | None = None
    setup: list[str] = Field(default_factory=list)  # 같은 대화에서 먼저 묻는 질문 (후속 질문용)
    tags: list[str] = Field(default_factory=list)
    note: str = ""

    @model_validator(mode="after")
    def _check_expected(self) -> Question:
        if self.expected_status is Status.ERROR:
            raise ValueError("ERROR는 기대 상태로 쓸 수 없습니다.")
        if (self.expected_status is Status.ANSWER) != (self.expected_rows is not None):
            raise ValueError("expected_rows는 기대 상태가 ANSWER일 때만, 그리고 반드시 적습니다.")
        if self.gold_sql is not None and self.expected_status is not Status.ANSWER:
            raise ValueError("gold_sql은 기대 상태가 ANSWER일 때만 적습니다.")
        return self


class Outcome(_Model):
    """시스템이 질문 하나에 돌려준 결과."""

    status: Status
    rows: list[list[Any]] = Field(default_factory=list)  # ANSWER일 때의 결과 값
    reason_code: str | None = None
    # 0이면 실행기가 잰 시간으로 채운다. NaN과 무한대는 JSON으로 남길 수 없어서 받지 않는다.
    seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    sql: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)  # 시스템별 부가 기록 (예: Judge 판정)


class System(Protocol):
    """비교할 시스템이 지킬 모양. name은 영문, 숫자, 밑줄, 하이픈만 쓴다 (예: B0, B1, B2)."""

    name: str

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome: ...


def load_questions(path: str | Path) -> list[Question]:
    """YAML 질문 파일을 읽는다. 형식이 틀리거나 id가 겹치면 오류를 낸다."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("질문 파일은 질문 목록이어야 합니다.")
    questions = [Question.model_validate(item) for item in data]
    ids = [q.id for q in questions]
    duplicated = sorted({i for i in ids if ids.count(i) > 1})
    if duplicated:
        raise ValueError(f"질문 id가 겹칩니다: {', '.join(duplicated)}")
    return questions
