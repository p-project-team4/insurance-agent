"""모듈 교체 지점 (swap points).

그래프 노드는 아래 Protocol만 부른다. 지금은 mocks.py의 규칙 기반 구현을 쓰고,
실제 모듈이 준비되면 같은 메서드를 가진 객체를 Components에 넣어 바꾼다.

| 교체 지점       | 지금 (mock)               | 나중에 (실제 모듈)                          |
|-----------------|---------------------------|---------------------------------------------|
| Guard           | 키워드·정규식 차단 규칙   | 정책 가드 + LLM 분류기                      |
| ScopeChecker    | 범위 밖 키워드, 기간 검사 | 시맨틱 레이어(지원 항목·데이터 기간 메타)   |
| ClarifyDetector | 모호한 표현 키워드        | LLM 의도 파서 (Query IR 생성 단계)          |
| QueryEngine     | 고정 mock 답변            | nl2sql_core.engine (해석·컴파일·실행 전 검사·실행) |
| ResultValidator | 규칙 기반 결과 검증       | 결과·근거 검증 (합계 대조, 허용 컬럼 등)    |

역할 나눔 (팀 결정)
- 실행 전 검사(허용 대상·금지 컬럼·위험 SQL)는 엔진 책임이다. backend는 따로 검사하지 않고
  EngineResult.status(BLOCK/ABSTAIN/CLARIFY/RETRY)를 그대로 따른다.
- 엔진 성공은 EngineStatus.EXECUTED다. ANSWER는 결과 검증을 통과한 뒤 backend가 붙인다.
- 결과 검증은 backend의 별도 노드(validate_result)가 ResultValidator로 한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

# EngineResult·EngineStatus는 공용 계약(insurance_common)에 있다. 여기서 다시 내보낸다.
from insurance_common.contracts import EmptyReason, EngineResult, EngineStatus

__all__ = [
    "ClarifyDetector",
    "Components",
    "Decision",
    "EngineResult",
    "EngineStatus",
    "Guard",
    "QueryEngine",
    "ResultValidator",
    "ScopeChecker",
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
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class ClarifyDetector(Protocol):
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class QueryEngine(Protocol):
    """질문을 해석해 SQL을 만들고, 실행 전 검사를 거쳐 실행한다.

    실행 전 검사(허용 대상·금지 컬럼·위험 SQL)는 엔진 책임이다. 걸리면 실행하지 말고
    EngineResult.status 에 BLOCK/ABSTAIN/CLARIFY/RETRY 를 담아 돌려준다. 성공이면 EXECUTED.
    feedback 은 재해석 때 이전 시도의 실패 사유 목록이다 (처음 시도면 빈 목록).
    """

    def run(
        self, question: str, target: str | None, history: list[dict], feedback: list[str]
    ) -> EngineResult: ...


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
    engine: QueryEngine
    validator: ResultValidator
