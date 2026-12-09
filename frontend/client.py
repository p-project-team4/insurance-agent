"""백엔드와 통신하는 부분.

화면 코드(app.py)는 이 파일의 ask()만 부른다.
- 환경변수 API_URL이 없으면 mock 응답을 쓴다.
- API_URL이 있으면 FastAPI 서버로 POST 요청을 보낸다.
응답 형식이 바뀌면 normalize()만 고치면 된다.
"""

import os
import uuid

API_URL = os.getenv("API_URL")  # 예: http://localhost:8000/query
QUESTION_MAX_LEN = 500  # 백엔드 contracts.QUESTION_MAX_LEN과 같게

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
    except requests.Timeout:
        return _error("응답 시간이 60초를 넘었습니다. 잠시 후 다시 시도하세요.")
    except requests.ConnectionError:
        return _error(f"백엔드에 연결할 수 없습니다. 서버가 켜져 있는지 확인하세요 ({API_URL}).")
    except Exception as e:  # 그 밖의 요청 오류
        return _error(f"백엔드 호출 실패: {e}")

    if r.status_code == 422:  # 요청 형식 오류 (질문 길이, 대상자 ID 형식 등)
        return _error(f"질문 형식이 올바르지 않습니다. 질문은 1~{QUESTION_MAX_LEN}자, "
                      "대상자 ID는 영문·숫자·한글·-·_ 1~20자로 입력하세요.")
    if r.status_code >= 400:
        try:  # 백엔드는 500일 때도 {"status": "ERROR", "message": ...}를 보낸다
            body = r.json()
            msg = body.get("message") if isinstance(body, dict) else None
        except ValueError:
            msg = None
        return _error(msg or f"백엔드 오류 (HTTP {r.status_code}). 잠시 후 다시 시도하세요.")
    try:
        return normalize(r.json())
    except ValueError:
        return _error("백엔드 응답을 읽을 수 없습니다 (JSON 형식 아님).")


def _error(message: str) -> dict:
    return normalize({"status": "ERROR", "message": message})


def normalize(resp: dict) -> dict:
    """응답에 빠진 필드를 기본값으로 채우고, 형식이 어긋난 값은 화면이 깨지지 않게 정리한다.

    백엔드 형식이 바뀌면 여기서 맞춘다.
    """
    if not isinstance(resp, dict):
        resp = {"status": "ERROR", "message": "백엔드 응답 형식이 올바르지 않습니다."}

    status = str(resp.get("status", "ERROR")).upper()
    if status not in STATUSES:
        status = "ERROR"

    ev = resp.get("evidence")
    ev = ev if isinstance(ev, dict) else {}
    return {
        "status": status,
        "answer": _text(resp.get("answer")) or "",
        "message": _text(resp.get("message")),
        "clarify_options": _unique_texts(resp.get("clarify_options")),
        "table": _table(resp.get("table")),  # {"columns": [...], "rows": [[...], ...]} 또는 None
        "reason_code": _text(resp.get("reason_code")),  # BLOCK·ABSTAIN 이유 코드 (백엔드 PR #10)
        "request_id": _text(resp.get("request_id")),  # 감사 로그에서 찾을 때 쓰는 요청 ID
        "evidence": {
            "semantic": _semantic(ev.get("semantic")),  # 시맨틱 레이어 해석 근거 (없으면 None)
            "applied_rules": _texts(ev.get("applied_rules")),
            "scope": ev.get("scope") if isinstance(ev.get("scope"), dict) else {},
            "row_count": _int(ev.get("row_count")),
            "truncated": ev.get("truncated") is True,
            "empty_reason": _text(ev.get("empty_reason")),  # 0건일 때: "NO_DATA_IN_RANGE" / "NO_MATCH"
            "validation": _validation(ev.get("validation")),
            "sql": _text(ev.get("sql")),
            "query_ir": ev.get("query_ir") if isinstance(ev.get("query_ir"), (dict, list)) else None,
        },
    }


# ---------- normalize()가 쓰는 정리 함수 ----------
def _text(value) -> str | None:
    return None if value is None else str(value)


def _texts(value) -> list:
    """문자열 하나가 오면 목록 하나로 감싼다 (글자 단위로 쪼개지지 않게)."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v is not None]
    return [str(value)]


def _unique_texts(value) -> list:
    """재질문 선택지: 같은 선택지가 두 번 오면 하나만 남긴다."""
    return list(dict.fromkeys(_texts(value)))


def _int(value) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _validation(value) -> list:
    """검증 결과는 {"check", "result"} 목록으로 맞춘다. 문자열만 오면 결과를 '확인 필요'로 둔다."""
    out = []
    for v in value if isinstance(value, list) else []:
        if isinstance(v, dict):
            out.append({"check": str(v.get("check", "")), "result": str(v.get("result", "확인 필요"))})
        elif v is not None:
            out.append({"check": str(v), "result": "확인 필요"})
    return out


def _semantic(value) -> dict | None:
    """evidence.semantic: 규칙 id 목록 3개와 기간 해석 기준. 형식이 어긋나면 None."""
    if not isinstance(value, dict):
        return None
    return {
        "semantic_rules": _texts(value.get("semantic_rules")),
        "default_rules": _texts(value.get("default_rules")),
        "constraint_rules": _texts(value.get("constraint_rules")),
        "time_basis": _text(value.get("time_basis")),
    }


def _table(value) -> dict | None:
    """표는 컬럼 목록과 행 목록이 있어야 그린다. 행 길이가 컬럼 수와 다르면 맞춰서 자르거나 빈칸을 채운다."""
    if not isinstance(value, dict):
        return None
    columns, rows = value.get("columns"), value.get("rows")
    if not isinstance(columns, list) or not columns or not isinstance(rows, list):
        return None
    width = len(columns)
    fixed = []
    for row in rows:
        row = list(row) if isinstance(row, (list, tuple)) else [row]
        fixed.append((row + [None] * width)[:width])
    return {"columns": [str(c) for c in columns], "rows": fixed}