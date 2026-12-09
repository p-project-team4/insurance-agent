"""그래프 실행과 응답 변환, 감사 로그.

API(api.py)는 QueryService.ask()만 부른다. 그래프 State → QueryResponse 변환은 여기서만 한다.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from query_service.answer_text import compose_answer
from query_service.column_labels import to_korean_columns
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
from query_service.logging_config import AUDIT_LOGGER
from query_service.ports import Components
from query_service.wiring import check_components_safety, default_components

audit_log = logging.getLogger(AUDIT_LOGGER)


class QueryService:
    def __init__(
        self,
        components: Components | None = None,
        checkpointer=None,
        *,
        enable_result_validation: bool | None = None,
        max_retries: int | None = None,
    ) -> None:
        # enable_result_validation, max_retries를 안 주면 config.py 값을 쓴다.
        components = components or default_components()  # 환경변수 QUERY_SERVICE_INTERPRETER·ENGINE
        check_components_safety(components)  # 직접 조립한 components에도 같은 안전장치 (#43)
        self.graph = build_graph(
            components,
            checkpointer,
            enable_result_validation=enable_result_validation,
            max_retries=max_retries,
        )
        # 같은 session_id 요청이 겹치면 둘 다 같은 체크포인트에서 시작해 한쪽 턴이 history에서
        # 사라질 수 있다. 그래서 세션마다 잠금을 두고 한 번에 한 턴만 실행한다.
        # 프로세스 안에서만 유효하다. 워커를 여러 개 띄우면 공유 저장소 기반 잠금이 필요하다.
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _session_lock(self, session_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(session_id, threading.Lock())

    def _config(self, session_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": session_id}}

    def history(self, session_id: str) -> list[dict]:
        snapshot = self.graph.get_state(self._config(session_id))
        return list(snapshot.values.get("history", [])) if snapshot.values else []

    def ask(self, req: QueryRequest) -> QueryResponse:
        started = time.perf_counter()
        with self._session_lock(req.session_id):
            turn = len(self.history(req.session_id)) + 1
            state_in = new_turn_state(req.session_id, req.question, req.target, turn)
            state = self.graph.invoke(state_in, self._config(req.session_id))
        state["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        write_audit_log(state)
        return to_response(state)


# ANSWER인데 결과가 잘렸을 때 사용자에게 보여 줄 안내
TRUNCATED_MESSAGE = (
    "결과가 너무 많아 앞부분만 표시했습니다. 기간이나 조건을 좁혀 다시 물어봐 주세요."
)


def _partial_range_from_scope(scope: dict[str, Any] | None) -> tuple[str, str, str, str] | None:
    if not isinstance(scope, dict):
        return None
    avail = scope.get("데이터 제공 범위")
    eff = scope.get("실제 반영 기간")
    if isinstance(avail, str) and isinstance(eff, str) and "~" in avail and "~" in eff:
        a_s, a_e = avail.split("~", 1)
        e_s, e_e = eff.split("~", 1)
        return (a_s, a_e, e_s, e_e)
    return None


def to_response(state: dict[str, Any]) -> QueryResponse:
    status = Status(state["status"])
    truncated = status is Status.ANSWER and bool(state.get("truncated"))
    partial_range = (
        _partial_range_from_scope(state.get("scope")) if status is Status.ANSWER else None
    )
    table = None
    # BLOCK이면 표를 절대 내보내지 않는다 (UI 규칙과 같음).
    if status is Status.ANSWER and state.get("columns"):
        # 컬럼 ID(claim_count 등)는 응답에서만 한국어 이름으로 바꾼다 (column_labels.py)
        table = Table(columns=to_korean_columns(state["columns"]), rows=state.get("rows", []))
    answer = state.get("answer") or ""
    if status is Status.ANSWER and not answer and state.get("columns"):
        # 실제 엔진은 표만 주고 문장은 비워 둔다. 표에 있는 값만으로 짧은 문장을 만든다.
        answer = compose_answer(
            state["columns"],
            state.get("rows") or [],
            state.get("query_ir"),
            empty_reason=state.get("empty_reason"),
            truncated=truncated,
            partial_range=partial_range,
        )
    message = state.get("message")
    if status is Status.ANSWER and not message:
        if truncated:
            message = TRUNCATED_MESSAGE
        elif partial_range is not None:
            a_s, a_e, e_s, e_e = partial_range
            eff_text = f"{e_s.replace('-', '.')}~{e_e.replace('-', '.')}"
            avail_text = f"{a_s.replace('-', '.')}~{a_e.replace('-', '.')}"
            req_period = (state.get("query_ir") or {}).get("period") or {}
            req_s, req_e = req_period.get("start"), req_period.get("end")
            req_part = (
                f"({req_s.replace('-', '.')}~{req_e.replace('-', '.')})"
                if isinstance(req_s, str) and isinstance(req_e, str)
                else ""
            )
            message = (
                f"요청 기간{req_part} 중 실제 데이터가 존재하는 구간({eff_text}, "
                f"전체 데이터 범위: {avail_text})만 집계했습니다."
            )
    return QueryResponse(
        status=status,
        answer=answer,
        message=message,
        clarify_options=state.get("clarify_options") or [],
        table=table,
        evidence=Evidence(
            semantic=state.get("semantic"),
            applied_rules=state.get("applied_rules") or [],
            scope=state.get("scope") or {},
            row_count=state.get("row_count"),
            truncated=truncated,
            empty_reason=state.get("empty_reason"),
            validation=[ValidationItem(**v) for v in state.get("validation") or []],
            # SQL·Query IR은 ANSWER일 때만 보여준다 (재시도 끝 ABSTAIN이면 로그에만 남는다)
            sql=state.get("sql") if status is Status.ANSWER else None,
            query_ir=state.get("query_ir") if status is Status.ANSWER else None,
        ),
        request_id=state.get("request_id"),
        reason_code=state.get("reason_code"),
    )


# 감사 로그에 남기기 전에 질문 원문에서 지우는 개인정보 패턴
PII_PATTERNS = [
    re.compile(r"\d{6}\s*-?\s*[1-4]\d{6}"),  # 주민등록번호
    re.compile(r"01[016789]\s*-?\s*\d{3,4}\s*-?\s*\d{4}"),  # 휴대전화 번호
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),  # 이메일
    re.compile(r"\d{4}[\s-]\d{4}[\s-]\d{4}[\s-]\d{1,4}"),  # 구분자 있는 카드번호
    re.compile(r"\d{3,6}-\d{2,6}-\d{3,8}"),  # 구분자 있는 계좌번호 (날짜 YYYY-MM-DD는 제외)
    re.compile(r"\d{6,}"),  # 그 밖의 긴 숫자 (계좌·카드·전화번호 등)
]
MASK = "[MASKED]"


def mask_pii(text: str | None) -> str | None:
    if text is None:
        return None
    for pattern in PII_PATTERNS:
        text = pattern.sub(MASK, text)
    return text


def build_log_record(state: dict[str, Any]) -> dict[str, Any]:
    """LOG_FIELDS만 골라 로그 레코드를 만든다.

    question은 개인정보 패턴을 가린 뒤 남기고, 개인정보 요청으로 차단된 질문(BLOCK_PII)은
    원문을 아예 남기지 않는다. target은 가명 ID라 그대로 남긴다.
    """
    record = {key: state.get(key) for key in LOG_FIELDS}
    if state.get("reason_code") == "BLOCK_PII":
        record["question"] = "[REDACTED:BLOCK_PII]"
    else:
        record["question"] = mask_pii(record.get("question"))
    return record


def write_audit_log(state: dict[str, Any]) -> None:
    audit_log.info(json.dumps(build_log_record(state), ensure_ascii=False, default=str))
