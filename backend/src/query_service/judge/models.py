"""Judge 입력과 판정 형식."""

from __future__ import annotations

from typing import Annotated, Literal

from insurance_common import QueryIR
from pydantic import BaseModel, ConfigDict, Field, model_validator

# Judge가 찾는 오류 5종. 사유 코드가 아니라 판정 결과의 별도 필드다 (docs/status-criteria.md).
ErrorType = Literal[
    "FILTER_MISSING",  # 필터 누락: 질문이 요구한 조건이 IR에 없음
    "EXTRA_CONDITION",  # 조건 추가: 질문에 없는 조건이 IR에 들어감
    "METRIC_CONFUSION",  # 지표 혼동: 질문과 다른 지표를 고름
    "TIME_BASIS_CONFUSION",  # 기준 시점 혼동: 사고월·지급월·계약 시작월 기준이 질문과 다름
    "AGGREGATION_ERROR",  # 집계 단위 오류: 집계 단위나 나누는 기준이 질문과 다름
]

Verdict = Literal["PASS", "RETRY", "CLARIFY"]
Option = Annotated[str, Field(min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JudgeRequest(_Model):
    """Judge에 보내는 입력. 실행 결과(행, 금액)를 담는 필드가 없어서 넣을 수 없다."""

    question: str = Field(min_length=1)
    query_ir: QueryIR
    # 이전 턴에서 답한 IR. 후속 질문("그래서 총 얼마야")은 질문만 보면 대상과 기간이 없어서,
    # 이게 없으면 멀쩡한 IR을 틀렸다고 판정하게 된다.
    previous_ir: QueryIR | None = None
    confirmed_context: list[str] = Field(default_factory=list)


class JudgeVerdict(_Model):
    """Claude가 돌려주는 판정 (Structured Outputs 형식).

    - PASS: IR이 질문의 의도와 같다. 오류 종류가 없어야 한다.
    - RETRY: 질문에 의도가 분명한데 IR이 다르다. 오류 종류가 하나 이상 있어야 한다.
    - CLARIFY: 질문 자체가 두 가지 이상으로 읽힌다. 선택지가 2개 이상 있어야 한다.

    규칙에 어긋나는 응답은 검증 오류가 되고, claude.py가 판정 실패로 처리한다.
    """

    verdict: Verdict
    error_types: list[ErrorType] = Field(default_factory=list)
    reason: str = Field(min_length=1)  # 판정 이유. RETRY면 재해석에 넘길 내용, CLARIFY면 재질문
    clarify_options: list[Option] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_consistency(self) -> JudgeVerdict:
        if self.verdict == "PASS" and self.error_types:
            raise ValueError("PASS에는 오류 종류가 없어야 합니다.")
        if self.verdict == "RETRY" and not self.error_types:
            raise ValueError("RETRY에는 오류 종류가 하나 이상 필요합니다.")
        # 같은 선택지가 두 번 들어오면 사용자가 고를 수 없다. 서로 다른 값이 2개 이상이어야 한다.
        distinct = {option.strip() for option in self.clarify_options if option.strip()}
        if self.verdict == "CLARIFY" and len(distinct) < 2:
            raise ValueError("CLARIFY에는 서로 다른 선택지가 2개 이상 필요합니다.")
        if self.verdict != "CLARIFY" and self.clarify_options:
            raise ValueError("선택지는 CLARIFY에서만 씁니다.")
        return self
