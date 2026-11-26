"""백엔드와 통신하는 부분.

화면 코드(app.py)는 이 파일의 ask()만 부른다.
- 환경변수 API_URL이 없으면 mock 응답을 쓴다.
- API_URL이 있으면 FastAPI 서버로 POST 요청을 보낸다.
응답 형식이 바뀌면 normalize()만 고치면 된다.
"""

import os
import uuid

API_URL = os.getenv("API_URL")  # 예: http://localhost:8000/query

STATUSES = {"ANSWER", "CLARIFY", "BLOCK", "ABSTAIN", "ERROR"}


def new_session_id() -> str:
    return uuid.uuid4().hex[:8]


def ask(session_id: str, question: str, target: str | None = None) -> dict:
    """질문 하나를 보내고 정리된 응답을 돌려준다."""
    if not API_URL:
        from mock_data import mock_answer

        return normalize(mock_answer(question, target))

    import requests

    payload = {"session_id": session_id, "question": question, "target": target}
    try:
        r = requests.post(API_URL, json=payload, timeout=60)
        r.raise_for_status()
        return normalize(r.json())
    except Exception as e:  # 연결 실패, 타임아웃, 형식 오류 등
        return normalize({"status": "ERROR", "message": f"백엔드 호출 실패: {e}"})


def normalize(resp: dict) -> dict:
    """응답에 빠진 필드를 기본값으로 채운다. 백엔드 형식이 바뀌면 여기서 맞춘다."""
    status = str(resp.get("status", "ERROR")).upper()
    if status not in STATUSES:
        status = "ERROR"

    ev = resp.get("evidence") or {}
    return {
        "status": status,
        "answer": resp.get("answer") or "",
        "message": resp.get("message"),
        "clarify_options": resp.get("clarify_options") or [],
        "table": resp.get("table"),  # {"columns": [...], "rows": [[...], ...]} 또는 None
        "evidence": {
            "applied_rules": ev.get("applied_rules") or [],
            "scope": ev.get("scope") or {},
            "row_count": ev.get("row_count"),
            "empty_reason": ev.get("empty_reason"),  # 0건일 때: "NO_DATA_IN_RANGE" / "NO_MATCH"
            "validation": ev.get("validation") or [],
            "sql": ev.get("sql"),
            "query_ir": ev.get("query_ir"),
        },
    }
