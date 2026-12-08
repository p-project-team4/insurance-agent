"""결과를 어떤 탭(표 / 타임라인 / 연결 표)으로 보여줄지 정하고, 표시용 값을 만든다.

백엔드 응답 형식은 바꾸지 않는다. 이미 오는 값만 쓴다.
- 타임라인: evidence.query_ir.group_by·dimensions에 월 차원(id가 `_month`로 끝남)이 있고,
  표에 서로 다른 달이 2개 이상일 때. 월 단위로 묶은 조회라는 시스템의 해석을 그대로 따른다.
- 연결 표: 표에 가명 ID 열과 역할 열이 함께 있을 때 (S2 연루자 연결).
  엔진이 연결 조회를 지원하면 Query IR 기준으로 바꾼다.
표 탭은 항상 있다. 판단이 틀려도 정보는 표에서 모두 볼 수 있다.
"""

from __future__ import annotations

import math
import re

from semantic import ir_dimensions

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
    if not any(d.endswith("_month") for d in ir_dimensions(ir)):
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


def is_blank(value) -> bool:
    """값이 없는 칸: None, 그리고 표로 바꿀 때 None이 바뀐 NaN."""
    return value is None or (isinstance(value, float) and math.isnan(value))


def fmt_value(value) -> str:
    """정수·실수는 천 단위 쉼표, 값이 없으면 "-" (0과 구분), 그 밖은 글자 그대로."""
    if is_blank(value):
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

# 사유 코드 → 멈춘 단계 (common/ ReasonCode 기준). 목록에 없거나 사유가 없으면 멈춘 단계를 단정하지 않는다.
_STOP_AT = {
    0: {  # 요청 이해: 판단(guard·scope·clarify)·해석(시맨틱 레이어)·Judge
        "BLOCK_PII", "BLOCK_PERSON_TARGETING", "BLOCK_CREDIT_INFO", "BLOCK_WRITE_REQUEST",
        "BLOCK_PROMPT_INJECTION", "BLOCK_SQL_FRAGMENT", "ABSTAIN_JUDGMENT", "ABSTAIN_UNSUPPORTED_ITEM",
        "ABSTAIN_CROSS_PERSON", "ABSTAIN_OUT_OF_RANGE", "CLARIFY_UNDEFINED_ROLE", "CLARIFY_SAME_ACCIDENT",
        "CLARIFY_NO_BASELINE", "CLARIFY_NO_TARGET", "CLARIFY_SEMANTIC", "BLOCK_SEMANTIC", "ABSTAIN_SEMANTIC",
        "CLARIFY_AMBIGUOUS_IR", "ABSTAIN_JUDGE_FAILED",
    },
    1: {"BLOCK_SCOPE_VIOLATION", "CLARIFY_NO_DATE_TYPE", "ABSTAIN_PRECHECK_FAILED"},  # 데이터 조회
    2: {"ABSTAIN_RESULT_INVALID"},  # 답변 검증
}

PASSED = "통과"            # 응답에 그 단계의 근거가 있음
INFERRED = "통과(추정)"    # 최종 처리 상태로 미루어 본 것. 그 단계의 근거는 응답에 없음
UNKNOWN = "확인 불가"
NEEDS_CHECK = "확인 필요"  # 검증 항목 중 통과가 아닌 것이 있음
NOT_RUN = "진행 안 함"


def _stop_stage(code: str | None) -> int | None:
    for stage, codes in _STOP_AT.items():
        if code in codes:
            return stage
    return None


def _stage_evidence(resp: dict, stage: int) -> str | None:
    """그 단계를 통과했다는 근거가 응답에 있으면 PASSED/NEEDS_CHECK, 없으면 None."""
    ev = resp.get("evidence") or {}
    if stage == 0:
        return PASSED if ev.get("query_ir") else None          # 해석 결과(Query IR)가 있음
    if stage == 1:
        return PASSED if ev.get("sql") or ev.get("row_count") is not None else None  # 실행 SQL·행 수가 있음
    checks = ev.get("validation") or []
    if not checks:
        return None
    results = {check.get("result") for check in checks}
    if results - {"통과", "해당 없음", "꺼짐", "잘림: 앞부분만 표시"}:
        return NEEDS_CHECK
    if "꺼짐" in results:
        return "검증 꺼짐"
    if results == {"해당 없음"}:
        return "해당 없음"
    return PASSED


def pipeline_stages(resp: dict) -> list[dict]:
    """[{"name": 단계, "state": 통과 | 통과(추정) | 확인 필요 | 재질문 | 차단 | 보류 | 진행 안 함 | 확인 불가}, ...]

    응답이 근거를 담고 있을 때만 단계를 확정한다.
    - ANSWER: 단계마다 근거(query_ir, sql·행 수, 검증 항목)가 있으면 통과, 없으면 통과(추정)
    - CLARIFY·BLOCK·ABSTAIN: 사유 코드로 멈춘 단계를 알 수 있을 때만 표시. 모르면 모든 단계 확인 불가
    - ERROR(연결 실패·응답 손실 등): 어디까지 처리됐는지 알 수 없으므로 모든 단계 확인 불가
    """
    status = resp.get("status")
    if status == "ANSWER":
        return [{"name": n, "state": _stage_evidence(resp, i) or INFERRED} for i, n in enumerate(STAGES)]
    stop = _stop_stage(resp.get("reason_code")) if status in _STOP_LABEL else None
    if stop is None:
        return [{"name": n, "state": UNKNOWN} for n in STAGES]
    out = []
    for i, n in enumerate(STAGES):
        if i < stop:
            state = _stage_evidence(resp, i) or INFERRED
        elif i == stop:
            state = _STOP_LABEL[status]
        else:
            state = NOT_RUN
        out.append({"name": n, "state": state})
    return out


# ---------------- 조회 이력 ----------------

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


# ---------------- 결과 카드: 표 옆 차트, 표 아래 Note ----------------

BLOCKED_QUESTION = "차단된 요청 (질문 원문 비노출)"


def card_question(question: str | None, status: str | None) -> str:
    """질의 카드 제목. 차단된 요청은 식별정보가 있을 수 있어 원문을 보여주지 않는다 (회신 보고서와 같은 규칙)."""
    return BLOCKED_QUESTION if status == "BLOCK" else (question or "")


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and not is_blank(value)


def chart_spec(table: dict | None) -> dict | None:
    """표 옆에 작은 차트를 그릴지. {"x": 열 번호, "y": 열 번호, "kind": "line" | "bar"} 또는 None.

    - 첫 열이 글자(월·항목)이고, 그 뒤에 숫자 열이 있고, 값이 있는 행이 2개 이상일 때만 그린다.
    - 첫 열 값이 겹치면(예: 사고월 × 지급월처럼 다른 차원이 더 있는 표) 두 열만으로는 값이 합쳐 보이므로 그리지 않는다.
    - 첫 열이 모두 "YYYYMM"이면 월별 추이(선), 아니면 항목별 분포(막대).
    - 값이 없는 칸(NULL)은 차트에서 빈 점으로 남는다. 0으로 채우지 않는다.
    """
    if not table or not table.get("rows") or len(table["columns"]) < 2:
        return None
    rows = table["rows"]
    if any(_is_number(r[0]) for r in rows if r):
        return None
    firsts = [r[0] for r in rows if r]
    if any(is_blank(v) for v in firsts) or len(set(firsts)) != len(firsts):
        return None  # 첫 열에 빈 값이 있거나 값이 겹치면 x축을 만들 수 없다
    for j in range(1, len(table["columns"])):
        values = [r[j] for r in rows if j < len(r)]
        if all(_is_number(v) or is_blank(v) for v in values) and sum(_is_number(v) for v in values) >= 2:
            kind = "line" if all(is_month(r[0]) for r in rows if r) else "bar"
            return {"x": 0, "y": j, "kind": kind}
    return None


def has_blank_cell(table: dict | None) -> bool:
    return bool(table and any(is_blank(v) for r in table.get("rows") or [] for v in r))


def table_notes(resp: dict, rules: list[str]) -> list[tuple[str, str]]:
    """표 아래 Note 줄: [(라벨, 내용), ...]. 응답에 있는 값만 쓴다.

    rules: 사람이 읽는 적용 기준 문장 (semantic.engine_rules 결과).
    """
    ev = resp.get("evidence") or {}
    lines = []
    if rules:
        lines.append(("적용 기준", " · ".join(rules)))
    if ev.get("scope"):
        lines.append(("조회 범위", " · ".join(f"{k}: {v}" for k, v in ev["scope"].items())))
    if ev.get("row_count") is not None:
        text = f"{ev['row_count']:,}행"
        if ev.get("truncated"):
            text += " (행 수 상한으로 앞부분만 반환)"
        lines.append(("반환 행 수", text))
    if has_blank_cell(resp.get("table")):
        lines.append(("빈 칸(-)", "값이 제공되지 않은 칸(NULL)입니다. 0과 다르며, 원인은 근거 패널의 사유·검증을 함께 확인하세요."))
    lines.append(("유의", "값은 기록된 데이터 기준이며, 사기·지급 여부 판단이 아닙니다."))
    return lines
