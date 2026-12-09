"""SIU 회신 보고서 초안 만들기.

대화 중 "보고서에 추가"로 담은 응답(정규화된 응답, client.normalize 결과)을 모아 마크다운 초안을 만든다.
- ANSWER  → "확인된 사항": 답변 문장 + 결과 표 + 근거(적용 기준, 조회 범위, 행 수, 검증)
- BLOCK / ABSTAIN → "제공하지 않은 항목": 사유 (BLOCK은 질문 원문을 싣지 않음: 식별정보가 들어 있을 수 있음)
- CLARIFY → 담지 않음 (선택지를 고른 뒤의 응답을 담는다)

사기 여부나 지급 여부 판단 문장은 넣지 않는다. 이 초안은 조회 결과 정리용이다.
SQL은 내부 확인용이라 보고서에 넣지 않는다 (근거 패널에서 확인).
"""

from __future__ import annotations

from datetime import datetime

from reason_codes import REASON_LABELS
from semantic import engine_rules

MAX_TABLE_ROWS = 20  # 보고서에 넣는 표 행 수 상한 (나머지는 "외 N건"으로 표시)

_STATUS_LABEL = {"BLOCK": "차단", "ABSTAIN": "보류"}

_EMPTY_REASON = {
    "NO_DATA_IN_RANGE": "데이터 범위 밖",
    "NO_MATCH": "조건에 맞는 데이터 없음",
}


def make_item(question: str, resp: dict, scenario: str | None = None) -> dict:
    """보고서에 담을 항목 하나. app.py에서 '보고서에 추가'를 누를 때 만든다."""
    return {
        "question": question,
        "scenario": scenario,
        "status": (resp.get("status") or "").upper(),
        "answer": resp.get("answer"),
        "message": resp.get("message"),
        "reason_code": resp.get("reason_code"),
        "request_id": resp.get("request_id"),
        "table": resp.get("table") or {},
        "evidence": resp.get("evidence") or {},
        "added_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def can_add(resp: dict) -> bool:
    """보고서에 담을 수 있는 응답인지 (CLARIFY는 담지 않음)."""
    return (resp.get("status") or "").upper() in {"ANSWER", "BLOCK", "ABSTAIN"}


def same_item(a: dict, b: dict) -> bool:
    """같은 질문·같은 처리를 두 번 담지 않기 위한 비교."""
    return a.get("question") == b.get("question") and a.get("status") == b.get("status")


# ---------- 마크다운 조각 ----------

def _esc(v) -> str:
    """표 칸 안의 | 와 줄바꿈 처리."""
    s = "" if v is None else str(v)
    return s.replace("|", "\\|").replace("\n", " ")


def _fmt(v) -> str:
    if v is None:
        return "-"  # 값이 없는 칸(NULL). 화면 결과 표와 같이 0과 구분한다
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return _esc(v)


def _table_md(table: dict) -> str:
    cols = table.get("columns") or []
    rows = table.get("rows") or []
    if not cols or not rows:
        return ""
    lines = [
        "| " + " | ".join(_esc(c) for c in cols) + " |",
        "| " + " | ".join("---" for _ in cols) + " |",
    ]
    for r in rows[:MAX_TABLE_ROWS]:
        cells = list(r) + [""] * (len(cols) - len(r))
        lines.append("| " + " | ".join(_fmt(c) for c in cells[: len(cols)]) + " |")
    if len(rows) > MAX_TABLE_ROWS:
        lines.append(f"\n_외 {len(rows) - MAX_TABLE_ROWS}건은 생략 (전체는 조회 화면에서 확인)_")
    return "\n".join(lines)


def _scope_text(scope) -> str:
    if isinstance(scope, dict):
        return ", ".join(f"{k} {v}" for k, v in scope.items())
    return _esc(scope) if scope else ""


def _validation_text(validation) -> str:
    if not validation:
        return ""
    if isinstance(validation, list):
        parts = []
        for v in validation:
            if isinstance(v, dict):
                parts.append(f"{v.get('check', '')} {v.get('result', '')}".strip())
            else:
                parts.append(str(v))
        return ", ".join(p for p in parts if p)
    return str(validation)


def _evidence_md(ev: dict, request_id: str | None) -> str:
    lines = []
    rules = engine_rules({"evidence": ev})  # 시맨틱 규칙 id는 빼고 문장만
    if rules:
        lines.append("- 적용 기준: " + "; ".join(map(str, rules)))
    scope = _scope_text(ev.get("scope"))
    if scope:
        lines.append("- 조회 범위: " + scope)
    if ev.get("row_count") is not None:
        rc = f"- 반환 행 수: {_fmt(ev['row_count'])}"
        if ev.get("empty_reason"):
            rc += f" ({_EMPTY_REASON.get(ev['empty_reason'], ev['empty_reason'])})"
        if ev.get("truncated"):
            rc += " (행 수 상한으로 결과 일부만 반환)"
        lines.append(rc)
    val = _validation_text(ev.get("validation"))
    if val:
        lines.append("- 검증: " + val)
    if request_id:
        lines.append(f"- 요청 ID: `{request_id}`")
    return "\n".join(lines)


# ---------- 보고서 ----------

BLOCKED_QUESTION = "차단된 요청 (질문 원문 생략)"


def build_report(items: list[dict], target: str, session_id: str | None = None,
                 request_no: str | None = None) -> str:
    """담은 항목으로 회신 보고서 초안(마크다운)을 만든다."""
    answered = [it for it in items if it.get("status") == "ANSWER"]
    withheld = [it for it in items if it.get("status") in ("BLOCK", "ABSTAIN")]

    out = ["# 조사 회신 보고서 (초안)", ""]
    out.append("| 항목 | 내용 |")
    out.append("| --- | --- |")
    if request_no:
        out.append(f"| 요청 번호 | {_esc(request_no)} |")
    out.append(f"| 요청 대상자 (가명 ID) | {_esc(target)} |")
    out.append(f"| 작성 시각 | {datetime.now().strftime('%Y-%m-%d %H:%M')} |")
    if session_id:
        out.append(f"| 조회 세션 | `{_esc(session_id)}` |")
    out.append(f"| 확인 항목 / 미제공 항목 | {len(answered)}건 / {len(withheld)}건 |")
    out.append("")

    out.append("## 1. 확인된 사항")
    out.append("")
    if not answered:
        out.append("_담은 항목이 없습니다._")
        out.append("")
    for n, it in enumerate(answered, 1):
        title = f"### 1-{n}. {_esc(it['question'])}"
        if it.get("scenario"):
            title += f"  _({_esc(it['scenario'])})_"
        out += [title, ""]
        if it.get("answer"):
            out += [str(it["answer"]), ""]
        tbl = _table_md(it.get("table") or {})
        if tbl:
            out += [tbl, ""]
        ev = _evidence_md(it.get("evidence") or {}, it.get("request_id"))
        if ev:
            out += ["**근거**", "", ev, ""]

    out.append("## 2. 제공하지 않은 항목")
    out.append("")
    if not withheld:
        out.append("_없음_")
        out.append("")
    else:
        out.append("| 질문 | 처리 | 사유 |")
        out.append("| --- | --- | --- |")
        for it in withheld:
            reason = it.get("message") or it.get("answer") or ""
            if it.get("reason_code"):
                code = it["reason_code"]
                tag = f"{REASON_LABELS[code]} · {code}" if code in REASON_LABELS else code
                reason = f"[{tag}] {reason}"
            # 차단된 요청은 질문에 식별정보가 들어 있을 수 있어 원문을 싣지 않는다 (백엔드 감사 로그와 같은 원칙)
            question = BLOCKED_QUESTION if it["status"] == "BLOCK" else it["question"]
            out.append(f"| {_esc(question)} | {_STATUS_LABEL[it['status']]} | {_esc(reason)} |")
        out.append("")

    out.append("## 3. 유의사항")
    out.append("")
    out.append("- 이 문서는 요청 대상자에 대한 데이터 조회 결과를 정리한 초안이며, 사기 여부나 보험금 지급 여부를 판단하지 않습니다.")
    out.append("- 각 수치는 표시된 조회 범위와 적용 기준 안에서만 유효합니다.")
    out.append("- 차단된 요청은 식별정보가 포함될 수 있어 질문 원문을 싣지 않았습니다.")
    out.append("- 회신 전에 담당자가 내용을 확인하고 수정해야 합니다.")
    out.append("")
    return "\n".join(out)
