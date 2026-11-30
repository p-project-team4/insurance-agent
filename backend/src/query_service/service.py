"""그래프 실행과 응답 변환, 감사 로그.

API(api.py)는 QueryService.ask()만 부른다. 그래프 State → QueryResponse 변환은 여기서만 한다.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from query_service.contracts import (
    Evidence,
    QueryRequest,
    QueryResponse,
    Status,
    Table,
    ValidationItem,
)
from query_service.graph import build_graph, new_turn_state
from query_service.graph.state import LOG_FIELDS
from query_service.mocks import mock_components
from query_service.ports import Components

audit_log = logging.getLogger("query_service.audit")


class QueryService:
    def __init__(self, components: Components | None = None, checkpointer=None) -> None:
        self.graph = build_graph(components or mock_components(), checkpointer)

    def _config(self, session_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": session_id}}

    def history(self, session_id: str) -> list[dict]:
        snapshot = self.graph.get_state(self._config(session_id))
        return list(snapshot.values.get("history", [])) if snapshot.values else []

    def ask(self, req: QueryRequest) -> QueryResponse:
        started = time.perf_counter()
        turn = len(self.history(req.session_id)) + 1
        state_in = new_turn_state(req.session_id, req.question, req.target, turn)
        state = self.graph.invoke(state_in, self._config(req.session_id))
        state["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        write_audit_log(state)
        return to_response(state)


def to_response(state: dict[str, Any]) -> QueryResponse:
    status = Status(state["status"])
    table = None
    # BLOCK이면 표를 절대 내보내지 않는다 (UI 규칙과 같음).
    if status is Status.ANSWER and state.get("columns"):
        table = Table(columns=state["columns"], rows=state.get("rows", []))
    return QueryResponse(
        status=status,
        answer=state.get("answer") or "",
        message=state.get("message"),
        clarify_options=state.get("clarify_options") or [],
        table=table,
        evidence=Evidence(
            applied_rules=state.get("applied_rules") or [],
            scope=state.get("scope") or {},
            row_count=state.get("row_count"),
            empty_reason=state.get("empty_reason"),
            validation=[ValidationItem(**v) for v in state.get("validation") or []],
            sql=state.get("sql"),
            query_ir=state.get("query_ir"),
        ),
        request_id=state.get("request_id"),
        reason_code=state.get("reason_code"),
    )


def build_log_record(state: dict[str, Any]) -> dict[str, Any]:
    return {key: state.get(key) for key in LOG_FIELDS}


def write_audit_log(state: dict[str, Any]) -> None:
    audit_log.info(json.dumps(build_log_record(state), ensure_ascii=False, default=str))
