"""결과를 어떤 탭(표 / 타임라인 / 연결 표)으로 보여줄지 정하고, 표시용 값을 만든다.

백엔드 응답 형식은 바꾸지 않는다. 이미 오는 값만 쓴다.
- 타임라인: evidence.query_ir.group_by에 월 차원(id가 `_month`로 끝남)이 있고,
  표에 서로 다른 달이 2개 이상일 때. 월 단위로 묶은 조회라는 시스템의 해석을 그대로 따른다.
- 연결 표: 표에 가명 ID 열과 역할 열이 함께 있을 때 (S2 연루자 연결).
  엔진이 연결 조회를 지원하면 Query IR 기준으로 바꾼다.
표 탭은 항상 있다. 판단이 틀려도 정보는 표에서 모두 볼 수 있다.
"""

from __future__ import annotations

import re

_MONTH_VALUE = re.compile(r"^\d{4}(0[1-9]|1[0-2])$")  # "YYYYMM" (월 01~12)


def is_month(value) -> bool:
    """날짜는 "YYYYMM" 글자로 온다(결과 표 형식 약속). 정수 202401 같은 금액은 월이 아니다."""
    return isinstance(value, str) and bool(_MONTH_VALUE.match(value))


def month_column(table: dict | None) -> int | None:
    """빈 값을 뺀 값이 모두 "YYYYMM" 글자인 첫 번째 열의 번호. 없으면 None."""
    if not table or not table.get("rows"):
        return None
    for i, _ in enumerate(table["columns"]):
        values = [r[i] for r in table["rows"] if i < len(r) and r[i] is not None]
        if values and all(is_month(v) for v in values):
            return i
    return None


def has_timeline(resp: dict) -> bool:
    ir = (resp.get("evidence") or {}).get("query_ir") or {}
    group_by = ir.get("group_by") if isinstance(ir, dict) else None
    if not isinstance(group_by, list) or not any(str(g).endswith("_month") for g in group_by):
        return False
    table = resp.get("table")
    col = month_column(table)
    if col is None:
        return False
    months = {r[col] for r in table["rows"] if col < len(r) and is_month(r[col])}
    return len(months) >= 2  # 빈 월은 세지 않는다


def has_links(resp: dict) -> bool:
    table = resp.get("table")
    if not table or not table.get("rows"):
        return False
    cols = [str(c) for c in table["columns"]]
    return any("가명" in c or "연루자" in c for c in cols) and any("역할" in c for c in cols)


def result_views(resp: dict) -> list[str]:
    """보여줄 탭 이름 목록. 표가 없으면 빈 목록."""
    if not resp.get("table") or not resp["table"].get("rows"):
        return []
    views = ["표"]
    if has_timeline(resp):
        views.append("타임라인")
    if has_links(resp):
        views.append("연결 표")
    return views


def fmt_month(value) -> str:
    return f"{value[:4]}.{value[4:]}" if is_month(value) else ("-" if value is None else str(value))


def fmt_value(value) -> str:
    """정수·실수는 천 단위 쉼표, 그 밖은 글자 그대로."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return str(value)


def timeline_legend(table: dict) -> str:
    """타임라인 위에 한 번 보여줄 열 이름 (월 열 제외). 예: "지급사유 · 지급액(천원)"."""
    col = month_column(table)
    return " · ".join(str(c) for i, c in enumerate(table["columns"]) if i != col)


def timeline_events(table: dict) -> list[dict]:
    """타임라인 점 하나당 {"month": "2024.04", "text": "대인 · 1,200"}. 달 순서로 정렬.
    월이 빈 행은 타임라인에 찍지 않는다 (표 탭에는 그대로 있다)."""
    col = month_column(table)
    if col is None:
        return []
    events = []
    dated = [r for r in table["rows"] if col < len(r) and is_month(r[col])]
    for row in sorted(dated, key=lambda r: r[col]):
        text = " · ".join(fmt_value(v) for i, v in enumerate(row) if i != col)
        events.append({"month": fmt_month(row[col]), "text": text})
    return events


def link_rows(table: dict) -> list[dict]:
    """연결 표 카드 하나당 {"title": 첫 열 값, "items": [(열 이름, 값), ...]}."""
    cols = [str(c) for c in table["columns"]]
    return [
        {"title": fmt_value(row[0]), "items": [(cols[i], fmt_value(v)) for i, v in enumerate(row) if i > 0]}
        for row in table["rows"]
    ]


# ---------------- 처리 과정 (발표 자료의 3단계 파이프라인) ----------------

STAGES = ["요청 이해", "데이터 조회", "답변 검증"]
_STOP_LABEL = {"CLARIFY": "재질문", "BLOCK": "차단", "ABSTAIN": "보류"}
# 사유 코드로 어느 단계에서 멈췄는지 정한다. 목록에 없으면 1단계(요청 이해)에서 멈춘 것으로 본다.
_STOP_AT_QUERY = {"BLOCK_SCOPE_VIOLATION", "CLARIFY_NO_DATE_TYPE", "ABSTAIN_PRECHECK_FAILED"}
_STOP_AT_CHECK = {"ABSTAIN_RESULT_INVALID"}


def pipeline_stages(resp: dict) -> list[dict]:
    """[{"name": "요청 이해", "state": "통과" | "재질문" | "차단" | "보류" | "확인 불가" | "진행 안 함"}, ...]

    오류(연결 실패, 응답을 읽지 못함 등)는 백엔드가 어디까지 처리했는지 알 수 없으므로
    세 단계 모두 "확인 불가"로 둔다. 처리가 없었다는 뜻으로 읽히지 않게 하기 위해서다.
    """
    status = resp.get("status")
    if status == "ANSWER":
        return [{"name": n, "state": "통과"} for n in STAGES]
    if status == "ERROR" or status not in _STOP_LABEL:
        return [{"name": n, "state": "확인 불가"} for n in STAGES]
    code = resp.get("reason_code") or ""
    stop = 2 if code in _STOP_AT_CHECK else 1 if code in _STOP_AT_QUERY else 0
    label = _STOP_LABEL[status]
    return [
        {"name": n, "state": "통과" if i < stop else label if i == stop else "진행 안 함"}
        for i, n in enumerate(STAGES)
    ]


# ---------------- 해석 결과 (Query IR을 사람이 읽는 말로) ----------------

_ROLE = {"insured": "피보험자", "victim": "피해자"}
_DATE_TYPE = {"accident_month": "사고월 기준", "payment_month": "지급월 기준", "contract_start_month": "보험 시작월 기준"}


def ir_summary(ir) -> list[tuple[str, str]]:
    """Query IR → [("대상", "A (피보험자)"), ("지표", ...), ("기간", ...), ("묶는 기준", ...)].
    Query IR 형식(subject 등)이 아니면 빈 목록 (화면에서는 원본 JSON만 보여줌)."""
    if not isinstance(ir, dict) or "subject" not in ir:
        return []
    out = []
    subject = str(ir.get("subject"))
    role = _ROLE.get(ir.get("role"))
    out.append(("대상", f"{subject} ({role})" if role else subject))
    if ir.get("metrics"):
        out.append(("지표", ", ".join(map(str, ir["metrics"]))))
    period = ir.get("period")
    if isinstance(period, dict) and period.get("start"):
        basis = _DATE_TYPE.get(period.get("date_type"), period.get("date_type") or "기준 미정")
        out.append(("기간", f"{period['start']} ~ {period.get('end', '')} · {basis}"))
    else:
        out.append(("기간", "지정 없음 (기본 기간 규칙 적용)"))
    if ir.get("group_by"):
        out.append(("묶는 기준", ", ".join(map(str, ir["group_by"]))))
    if ir.get("dimensions"):
        out.append(("함께 본 항목", ", ".join(map(str, ir["dimensions"]))))
    return out


def history_rows(messages: list[dict]) -> list[dict]:
    """조회 이력: 질문 하나당 {"idx": 응답 메시지 번호, "at", "question", "status", "reason_code", "request_id"}."""
    rows, last_q = [], None
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_q = m.get("text")
        elif m.get("role") == "assistant":
            r = m.get("resp") or {}
            rows.append({"idx": i, "at": m.get("at", ""), "question": last_q, "status": r.get("status"),
                         "reason_code": r.get("reason_code"), "request_id": r.get("request_id")})
    return rows
