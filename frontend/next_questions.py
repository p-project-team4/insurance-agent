"""다음 질문 추천.

평가셋 시나리오(S1~S6)의 질문 순서를 그대로 써서, 지금까지 한 질문 다음 턴의 질문을 추천한다.
새 데이터는 만들지 않고 mock_data.example_questions(target, show_all=True)만 사용한다.

- 기준 질문: 이번 조사에서 한 질문 중 시나리오에 있는 가장 최근 질문
  (재질문 선택지나 자유 입력처럼 시나리오에 없는 질문이 끼어도 흐름을 이어 간다)
- 이미 한 질문은 다시 추천하지 않는다.
"""

from __future__ import annotations

import re

from mock_data import example_questions

# 처리 상태별 추천 여부
#   ANSWER  : 다음 턴 질문 추천
#   ABSTAIN : 추천 (보류된 질문은 넘기고 조사 계속)
#   BLOCK   : 추천 (허용 범위 안의 다음 질문으로 안내)
#   CLARIFY : 추천하지 않음 (재질문 선택지 버튼이 우선)
#   ERROR   : 추천하지 않음
_SUGGEST_STATUSES = {"ANSWER", "ABSTAIN", "BLOCK"}


def _key(text: str) -> str:
    """띄어쓰기·문장부호 차이를 무시하고 비교하기 위한 키."""
    return re.sub(r"[\s?？!.,~]+", "", text or "")


def _find(question: str, target: str | None) -> tuple[str, int, list[str]] | None:
    """질문이 어느 시나리오의 몇 번째 턴인지 찾는다. 없으면 None."""
    k = _key(question)
    for group, qs in example_questions(target, show_all=True).items():
        for i, q in enumerate(qs):
            if _key(q) == k:
                return group, i, qs
    return None


def scenario_of(question: str, target: str | None) -> str | None:
    """질문이 속한 시나리오 이름 (보고서에서 표시)."""
    found = _find(question, target)
    return found[0] if found else None


def anchor_scenario(asked: list[str], target: str | None) -> str | None:
    """지금까지 한 질문 중 시나리오에 있는 가장 최근 질문의 시나리오."""
    for q in reversed(asked):
        found = _find(q, target)
        if found:
            return found[0]
    return None


def suggest_next(asked: list[str] | str, target: str | None, status: str | None = "ANSWER",
                 k: int = 2) -> list[str]:
    """다음에 물어볼 질문을 최대 k개 돌려준다.

    asked: 이번 조사에서 한 질문 목록(오래된 순). 질문 하나만 문자열로 줘도 된다.
    - 마지막 응답이 CLARIFY·ERROR면 빈 목록
    - 시나리오에 있는 가장 최근 질문의 다음 턴부터, 이미 한 질문은 건너뛰고 k개
    - 시나리오 마지막까지 다 했거나, 시나리오 질문을 하나도 안 했으면 빈 목록
    """
    if (status or "").upper() not in _SUGGEST_STATUSES:
        return []
    if isinstance(asked, str):
        asked = [asked]
    done = {_key(q) for q in asked}
    for q in reversed(asked):
        found = _find(q, target)
        if found is None:
            continue
        _, i, qs = found
        return [n for n in qs[i + 1:] if _key(n) not in done][:k]
    return []
