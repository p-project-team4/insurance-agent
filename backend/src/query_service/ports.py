"""모듈 교체 지점 (swap points).

그래프 노드는 아래 Protocol만 부른다. 지금은 mocks.py의 규칙 기반 구현을 쓰고,
실제 모듈이 준비되면 같은 메서드를 가진 객체를 Components에 넣어 바꾼다.

| 교체 지점           | 지금 (mock)                 | 나중에 (실제 모듈)                       |
|---------------------|-----------------------------|------------------------------------------|
| Guard               | 키워드·정규식 차단 규칙     | 정책 가드 + LLM 분류기                   |
| ScopeChecker        | 범위 밖 키워드, 기간 검사   | 시맨틱 레이어(지원 항목·데이터 기간 메타)|
| ClarifyDetector     | 모호한 표현 키워드          | 시맨틱 레이어 CLARIFY로 흡수 예정        |
| QueryInterpreter    | 고정 Query IR               | SemanticLayerInterpreter (resolve)       |
| QueryJudge (선택)   | 없음 (Judge 노드 생략, B1)  | JudgeService(claude_judge) (B2)          |
| TargetScopeResolver | target → 고정 가명번호      | 인증·권한 정보로 허용 대상 결정          |
| QueryEngine         | 고정 mock 답변              | Nl2SqlEngineAdapter (compile_ir·실행)    |
| ResultValidator     | 규칙 기반 결과 검증         | 결과·근거 검증 (합계 대조, 허용 컬럼 등) |

역할 나눔 (팀 결정)
- 실행 전 검사(허용 대상·금지 컬럼·위험 SQL)는 엔진 책임이다. backend는 따로 검사하지 않고
  EngineResult.status(BLOCK/ABSTAIN/CLARIFY/RETRY)를 그대로 따른다.
- 엔진 성공은 EngineStatus.EXECUTED다. ANSWER는 결과 검증을 통과한 뒤 backend가 붙인다.
- 결과 검증은 backend의 별도 노드(validate_result)가 ResultValidator로 한다.
- 질의 해석(Query IR 만들기)은 interpret 노드가 QueryInterpreter로 한다.
  엔진은 질문 원문을 받지 않고 해석이 끝난 Query IR과 허용 범위(Scope)만 받는다:
  QueryEngine.run(ir, scope).
- 재해석은 retry 노드가 interpret로 돌아가 이전 실패 사유(feedback)를 넘기는 방식이다.
- Judge는 interpret 다음, engine 전에 IR이 질문의 뜻과 같은지 본다 (#26). Components.judge가
  None이면 노드를 넣지 않는다(B1). Judge 재해석도 같은 재해석 한도를 쓴다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

# EngineResult·EngineStatus는 공용 계약(insurance_common)에 있다. 여기서 다시 내보낸다.
from insurance_common import Period, QueryIR
from insurance_common.contracts import (
    EmptyReason,
    EngineResult,
    EngineStatus,
    InternalStatus,
    Scope,
    Status,
)
from semantic_layer.clarification import PendingClarification
from semantic_layer.intent import IntentConditions

from query_service.contracts import SemanticEvidence

if TYPE_CHECKING:  # judge 패키지는 semantic_layer를 불러오므로 실행할 때는 import하지 않는다
    from query_service.judge.decision import JudgeDecision

__all__ = [
    "ClarifyDetector",
    "Components",
    "Decision",
    "EngineResult",
    "EngineStatus",
    "Guard",
    "Interpretation",
    "QueryEngine",
    "QueryInterpreter",
    "QueryJudge",
    "QueryIR",
    "ResultValidator",
    "Scope",
    "ScopeChecker",
    "TargetScopeResolver",
    "ValidationOutcome",
]


@dataclass(frozen=True)
class Decision:
    """판단 단계(Guard/Scope/Clarify) 하나의 결과. hit=False면 다음 단계로 넘어간다."""

    hit: bool
    reason_code: str | None = None
    message: str | None = None
    applied_rules: list[str] = field(default_factory=list)
    clarify_options: list[str] = field(default_factory=list)
    empty_reason: EmptyReason | None = None

    @classmethod
    def passed(cls) -> Decision:
        return cls(hit=False)


# 해석 단계가 그대로 응답으로 끝낼 수 있는 상태
INTERPRET_STOP_STATUSES = frozenset({Status.CLARIFY, Status.BLOCK, Status.ABSTAIN})


@dataclass(frozen=True)
class Interpretation:
    """질의 해석 결과 (QueryInterpreter 반환).

    status가 RESOLVED면 query_ir를 들고 engine으로 간다.
    CLARIFY/BLOCK/ABSTAIN이면 reason_code·message를 그대로 응답한다.
    """

    status: InternalStatus | Status
    query_ir: QueryIR | None = None
    reason_code: str | None = None
    message: str | None = None
    applied_rules: list[str] = field(default_factory=list)
    clarify_options: list[str] = field(default_factory=list)

    attempted_ir: QueryIR | None = None
    semantic: SemanticEvidence | None = None
    requires_input: bool = False
    pending_conditions: IntentConditions | None = None
    starts_new_question: bool = False

    def __post_init__(self) -> None:
        # 문자열("RESOLVED", "CLARIFY" 등)로 받아도 enum으로 맞춘다
        status = self.status
        if not isinstance(status, InternalStatus | Status):
            status = (
                InternalStatus(status) if status in (InternalStatus.RESOLVED, InternalStatus.RETRY)
                else Status(status)
            )
            object.__setattr__(self, "status", status)
        if self.attempted_ir is not None and self.status is not InternalStatus.RETRY:
            raise ValueError("RETRY에만 attempted_ir를 넣을 수 있습니다.")
        if self.status is InternalStatus.RESOLVED:
            if self.query_ir is None:
                raise ValueError("RESOLVED에는 query_ir가 필요합니다.")
        elif self.status is InternalStatus.RETRY:
            if self.query_ir is not None or not (self.message or "").strip():
                raise ValueError("RETRY에는 실패 사유가 필요하고 실행할 query_ir는 없어야 합니다.")
        elif self.status not in INTERPRET_STOP_STATUSES:
            raise ValueError(f"해석 단계에서 쓸 수 없는 상태입니다: {self.status}")
        elif self.query_ir is not None:
            raise ValueError("RESOLVED가 아니면 query_ir를 넣지 않습니다.")

    @property
    def resolved(self) -> bool:
        return self.status is InternalStatus.RESOLVED


@dataclass(frozen=True)
class ValidationOutcome:
    """ResultValidator 결과. ok=False면 재해석(RETRY) 경로로 간다."""

    ok: bool
    checks: list[dict[str, str]] = field(default_factory=list)  # [{"check": ..., "result": ...}]
    failure_code: str | None = None  # 실패한 검사 코드 (예: RESULT_TOTAL_MISMATCH)
    message: str | None = None


class Guard(Protocol):
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class ScopeChecker(Protocol):
    def check_period(self, period: Period) -> Decision: ...

    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class ClarifyDetector(Protocol):
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class QueryInterpreter(Protocol):
    """질문을 Query IR로 해석한다 (시맨틱 레이어 자리).

    previous_ir 는 같은 세션에서 마지막으로 답한(ANSWER) 턴의 IR이다 (후속 질문 맥락, 없으면 None).
    pending_clarification이 있으면 그 대상의 미결 질문을 해석하며 previous_ir는 비워 둔다.
    attempted_ir는 이번 턴의 직전 실패 IR이며, IR 생성에 실패하면 None이다.
    feedback은 이번 턴에서 누적한 실패 사유다.
    """

    def interpret(
        self,
        question: str,
        target: str | None,
        history: list[dict],
        previous_ir: QueryIR | None,
        feedback: list[str],
        attempted_ir: QueryIR | None = None,
        pending_clarification: PendingClarification | None = None,
    ) -> Interpretation: ...


class QueryJudge(Protocol):
    """해석된 Query IR이 질문의 뜻과 같은지 SQL을 만들기 전에 판정한다 (LLM Judge, #26).

    previous_ir는 interpret와 같은 값(마지막 ANSWER 턴의 IR)이다. 실행 결과는 받지 않는다.
    판정 형식은 judge/decision.py의 JudgeDecision (PASS/RETRY/CLARIFY/ABSTAIN).
    """

    def check(
        self,
        question: str,
        query_ir: QueryIR,
        previous_ir: QueryIR | None = None,
        *,
        confirmed_context: list[str] | None = None,
    ) -> JudgeDecision: ...


class TargetScopeResolver(Protocol):
    """요청 대상자(target)를 엔진이 강제할 허용 범위(Scope)로 바꾼다. 못 바꾸면 None (BLOCK)."""

    def resolve(self, target: str | None) -> Scope | None: ...


class QueryEngine(Protocol):
    """해석이 끝난 Query IR을 SQL로 바꾸고, 실행 전 검사를 거쳐 실행한다.

    실행 전 검사(허용 대상·금지 컬럼·위험 SQL)는 엔진 책임이다. 걸리면 실행하지 말고
    EngineResult.status 에 BLOCK/ABSTAIN/CLARIFY/RETRY 를 담아 돌려준다. 성공이면 EXECUTED.
    오류(DB 연결 실패 등)는 상태가 아니라 예외로 올린다 (API가 ERROR로 바꾼다).
    """

    def run(self, ir: QueryIR, scope: Scope) -> EngineResult: ...


class ResultValidator(Protocol):
    """실행 결과를 검증한다 (결과 0건 원인, 합계 대조, 허용 컬럼 등)."""

    def validate(
        self, result: EngineResult, question: str, target: str | None
    ) -> ValidationOutcome: ...


@dataclass
class Components:
    guard: Guard
    scope: ScopeChecker
    clarify: ClarifyDetector
    interpreter: QueryInterpreter
    target_scope: TargetScopeResolver
    engine: QueryEngine
    validator: ResultValidator
    judge: QueryJudge | None = None  # None이면 Judge 노드 없이 interpret → engine (B1)
