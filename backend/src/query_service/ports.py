"""모듈 교체 지점 (swap points).

그래프 노드는 아래 Protocol만 부른다. 지금은 mocks.py의 규칙 기반 구현을 쓰고,
실제 모듈이 준비되면 같은 메서드를 가진 객체를 Components에 넣어 바꾼다.

| 교체 지점       | 지금 (mock)               | 나중에 (실제 모듈)                          |
|-----------------|---------------------------|---------------------------------------------|
| Guard           | 키워드·정규식 차단 규칙   | 정책 가드 + LLM 분류기                      |
| ScopeChecker    | 범위 밖 키워드, 기간 검사 | 시맨틱 레이어(지원 항목·데이터 기간 메타)   |
| ClarifyDetector | 모호한 표현 키워드        | LLM 의도 파서 (Query IR 생성 단계)          |
| QueryEngine     | 고정 mock 답변            | nl2sql_core.engine (컴파일·사전검사·실행·검증) |
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from query_service.contracts import EmptyReason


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


@dataclass
class EngineResult:
    """QueryEngine 반환 형식. nl2sql_core 실행기 반환 형식이 정해지면 여기에 맞춘다."""

    answer: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    sql: str | None = None
    query_ir: dict[str, Any] | None = None
    applied_rules: list[str] = field(default_factory=list)
    scope: dict[str, str] = field(default_factory=dict)
    validation: list[dict[str, str]] = field(default_factory=list)
    empty_reason: EmptyReason | None = None


class Guard(Protocol):
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class ScopeChecker(Protocol):
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class ClarifyDetector(Protocol):
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision: ...


class QueryEngine(Protocol):
    def run(self, question: str, target: str | None, history: list[dict]) -> EngineResult: ...


@dataclass
class Components:
    guard: Guard
    scope: ScopeChecker
    clarify: ClarifyDetector
    engine: QueryEngine
