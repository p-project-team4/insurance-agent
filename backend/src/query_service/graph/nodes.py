"""그래프 노드. 각 노드는 State를 받아 바꿀 필드만 dict로 돌려준다.

흐름:  guard ─BLOCK→ respond
         └→ scope ─ABSTAIN→ respond
              └→ clarify ─CLARIFY→ respond
                   └→ engine(ANSWER) → respond

노드는 ports.py의 Protocol만 부르므로, 모듈을 바꿔도 이 파일은 고치지 않는다.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from query_service.contracts import Status
from query_service.graph.state import GraphState, Turn
from query_service.ports import Components, Decision

NodeFn = Callable[[GraphState], dict[str, Any]]


def _timed(name: str, fn: NodeFn) -> NodeFn:
    """노드 실행 시간과 지나간 순서를 State에 남긴다."""

    def wrapper(state: GraphState) -> dict[str, Any]:
        started = time.perf_counter()
        update = fn(state)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        update["node_trace"] = [*state.get("node_trace", []), name]
        update["node_ms"] = {**state.get("node_ms", {}), name: elapsed}
        return update

    wrapper.__name__ = name
    return wrapper


def _decision_update(status: Status, decision: Decision) -> dict[str, Any]:
    if not decision.hit:
        return {}
    update: dict[str, Any] = {
        "status": status.value,
        "reason_code": decision.reason_code,
        "message": decision.message,
        "applied_rules": list(decision.applied_rules),
        "clarify_options": list(decision.clarify_options),
    }
    if decision.empty_reason is not None:
        update["empty_reason"] = decision.empty_reason.value
        update["row_count"] = 0
    return update


def make_nodes(c: Components) -> dict[str, NodeFn]:
    def guard(state: GraphState) -> dict[str, Any]:
        d = c.guard.check(state["question"], state.get("target"), state.get("history", []))
        return _decision_update(Status.BLOCK, d)

    def scope(state: GraphState) -> dict[str, Any]:
        d = c.scope.check(state["question"], state.get("target"), state.get("history", []))
        return _decision_update(Status.ABSTAIN, d)

    def clarify(state: GraphState) -> dict[str, Any]:
        d = c.clarify.check(state["question"], state.get("target"), state.get("history", []))
        return _decision_update(Status.CLARIFY, d)

    def engine(state: GraphState) -> dict[str, Any]:
        r = c.engine.run(state["question"], state.get("target"), state.get("history", []))
        return {
            "status": Status.ANSWER.value,
            "answer": r.answer,
            "columns": r.columns,
            "rows": r.rows,
            "sql": r.sql,
            "query_ir": r.query_ir,
            "row_count": len(r.rows),
            "empty_reason": r.empty_reason.value if r.empty_reason else None,
            "applied_rules": r.applied_rules,
            "scope": r.scope,
            "validation": r.validation,
        }

    def respond(state: GraphState) -> dict[str, Any]:
        """턴을 마무리하고 history에 요약을 붙인다 (다음 질문의 맥락)."""
        turn: Turn = {
            "question": state["question"],
            "status": state["status"],
            "reason_code": state.get("reason_code"),
            "query_ir": state.get("query_ir"),
        }
        return {"history": [turn]}

    return {
        name: _timed(name, fn)
        for name, fn in {
            "guard": guard,
            "scope": scope,
            "clarify": clarify,
            "engine": engine,
            "respond": respond,
        }.items()
    }


def route_after(next_node: str) -> Callable[[GraphState], str]:
    """판단 노드 뒤 분기: 상태가 정해졌으면 respond로, 아니면 다음 노드로."""

    def route(state: GraphState) -> str:
        return "respond" if state.get("status") else next_node

    route.__name__ = f"route_to_{next_node}"
    return route
