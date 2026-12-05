"""판정(JudgeVerdict)을 그래프가 쓸 결과(JudgeDecision)로 바꾼다.

| 판정            | action  | 그래프 처리 (graph/nodes.py의 judge 노드)                         |
|-----------------|---------|-------------------------------------------------------------------|
| PASS            | PASS    | engine으로 진행                                                   |
| RETRY           | RETRY   | failure(stage=judge, code=JUDGE_<오류 종류>)를 남기고 retry →      |
|                 |         | interpret 재해석. 한도를 넘으면 ABSTAIN_JUDGE_FAILED              |
| CLARIFY         | CLARIFY | CLARIFY_AMBIGUOUS_IR로 응답 (선택지 포함)                          |
| 판정 실패(None) | ABSTAIN | ABSTAIN_JUDGE_FAILED로 응답. 검사를 못 했으니 통과시키지 않는다    |
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from insurance_common import QueryIR

from query_service.contracts import ReasonCode
from query_service.judge.claude import Judge
from query_service.judge.models import JudgeRequest, JudgeVerdict

Action = Literal["PASS", "RETRY", "CLARIFY", "ABSTAIN"]

FAILED_MESSAGE = "질문 해석을 검증하지 못해 답을 확정할 수 없습니다."


@dataclass(frozen=True)
class JudgeDecision:
    action: Action
    reason_code: str | None = None  # 응답 사유 코드 (CLARIFY, ABSTAIN일 때)
    failure_code: str | None = None  # RETRY일 때 retry_reasons에 쌓을 코드
    message: str = ""  # RETRY면 재해석에 넘길 이유, CLARIFY면 재질문, ABSTAIN이면 보류 이유
    clarify_options: tuple[str, ...] = ()
    error_types: tuple[str, ...] = ()


def decide(verdict: JudgeVerdict | None) -> JudgeDecision:
    if verdict is None:
        return JudgeDecision(
            action="ABSTAIN",
            reason_code=ReasonCode.ABSTAIN_JUDGE_FAILED.value,
            message=FAILED_MESSAGE,
        )
    if verdict.verdict == "PASS":
        return JudgeDecision(action="PASS", message=verdict.reason)
    if verdict.verdict == "RETRY":
        return JudgeDecision(
            action="RETRY",
            # 오류가 여러 개면 첫 번째를 코드로 쓰고, 전체는 error_types에 남긴다.
            failure_code=f"JUDGE_{verdict.error_types[0]}",
            message=verdict.reason,
            error_types=tuple(verdict.error_types),
        )
    return JudgeDecision(
        action="CLARIFY",
        reason_code=ReasonCode.CLARIFY_AMBIGUOUS_IR.value,
        message=verdict.reason,
        clarify_options=tuple(verdict.clarify_options),
        error_types=tuple(verdict.error_types),
    )


class JudgeService:
    """그래프 노드가 부를 입구. judge는 claude_judge(...) 또는 테스트용 가짜 함수."""

    def __init__(self, judge: Judge) -> None:
        self.judge = judge

    def check(
        self,
        question: str,
        query_ir: QueryIR,
        previous_ir: QueryIR | None = None,
        *,
        confirmed_context: list[str] | None = None,
    ) -> JudgeDecision:
        request = JudgeRequest(
            question=question,
            query_ir=query_ir,
            previous_ir=previous_ir,
            confirmed_context=confirmed_context or [],
        )
        return decide(self.judge(request))
