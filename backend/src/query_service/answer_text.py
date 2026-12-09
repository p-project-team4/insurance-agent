"""엔진 결과 표 → 짧은 답변 문장.

실제 엔진(nl2sql_core)은 숫자 표만 돌려주고 답변 문장(answer)은 비워 둔다. mock 엔진은 문장을
만들어 줬기 때문에, 실제 엔진으로 바꾸면 화면 말풍선이 비어 보였다.
엔진이 문장을 주지 않은 ANSWER 턴에만 여기서 표를 보고 문장을 만든다 (service.to_response).

원칙
- 표에 있는 값만 옮긴다. 해석·판단("많은 편", "의심") 같은 말은 넣지 않는다.
- 지표 이름과 단위는 시맨틱 레이어 보험 카탈로그(column_labels와 같은 출처)를 쓴다.
- 기간·기준·역할은 Query IR에서 읽는다. 대상자 번호는 화면 요청 바에 이미 있어 넣지 않는다.
- 그룹별 결과(월별 등)는 구간 수만 말하고 값은 표로 보게 한다. 합계는 지표마다 더해도 되는지가
  달라서(중복 없는 건수 등) 문장에서 계산하지 않는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from typing import Any

DATE_TYPE_LABELS = {
    "accident_month": "사고발생월",
    "payment_month": "지급월",
    "contract_start_month": "계약시작월",
}
ROLE_LABELS = {"insured": "피보험자", "victim": "피해자"}


@lru_cache(maxsize=1)
def _catalog() -> tuple[dict[str, tuple[str, str | None]], dict[str, str]]:
    """{지표 ID: (이름, 단위)}, {차원 ID: 이름}."""
    from semantic_layer.service import INSURANCE_CATALOG, load_catalog

    catalog = load_catalog(INSURANCE_CATALOG)
    metrics = {m_id: (m.name, getattr(m, "unit", None)) for m_id, m in catalog.metrics.items()}
    dimensions = {d_id: d.name for d_id, d in catalog.dimensions.items()}
    return metrics, dimensions


def _has_final_consonant(word: str) -> bool:
    """마지막 글자에 받침이 있으면 True. 한글이 아니면(숫자·영문·괄호) 받침 없음으로 본다."""
    last = word.rstrip()[-1:] if word.strip() else ""
    if not ("가" <= last <= "힣"):
        return False
    return (ord(last) - ord("가")) % 28 != 0


def _topic(word: str) -> str:
    return f"{word}{'은' if _has_final_consonant(word) else '는'}"


def _object(word: str) -> str:
    return f"{word}{'을' if _has_final_consonant(word) else '를'}"


def _month(ym: str) -> str:
    year, _, month = ym.partition("-")
    return f"{year}년 {int(month)}월" if month else ym


def _lead_text(
    ir: dict[str, Any] | None,
    partial_range: tuple[str, str, str, str] | None = None,
) -> str:
    """'2018년 6월~2020년 6월(사고발생월 기준, 피해자로 관련된 건) ' 같은 머리말."""
    ir = ir or {}
    notes = []
    period = ir.get("period")
    span = ""
    if period:
        start, end = period.get("start"), period.get("end")
        req_span = _month(start) if start == end else f"{_month(start)}~{_month(end)}"
        if partial_range is not None:
            avail_s, avail_e, eff_s, eff_e = partial_range
            eff_span = _month(eff_s) if eff_s == eff_e else f"{_month(eff_s)}~{_month(eff_e)}"
            avail_span = f"{_month(avail_s)}~{_month(avail_e)}"
            span = f"요청하신 {req_span} 중 데이터가 존재하는 {eff_span}"
            notes.append(f"전체 데이터 범위: {avail_span}")
        else:
            span = req_span
        if basis := DATE_TYPE_LABELS.get(period.get("date_type", ""), ""):
            notes.append(f"{basis} 기준")
    if role := ROLE_LABELS.get(ir.get("role") or ""):
        notes.append(f"{role}로 관련된 건")
    note = f"({', '.join(notes)})" if notes else ""
    lead = f"{span}{note}" if span else (f"{', '.join(notes)}만 보면" if notes else "")
    return f"{lead} " if lead else ""


def _value_text(value: Any, unit: str | None) -> str:
    if value is None:
        return "기록 없음"
    if isinstance(value, int | float) and not isinstance(value, bool):
        number = f"{value:,}" if isinstance(value, int) else f"{value:,.2f}".rstrip("0").rstrip(".")
        return f"{number}{unit or ''}"
    return f"{value}{unit or ''}"


def compose_answer(
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    query_ir: dict[str, Any] | None,
    *,
    empty_reason: str | None = None,
    truncated: bool = False,
    partial_range: tuple[str, str, str, str] | None = None,
) -> str:
    """컬럼 ID와 행으로 한두 문장을 만든다. 만들 수 없으면 빈 문자열."""
    if not columns:
        return ""
    metrics, dimensions = _catalog()
    lead = _lead_text(query_ir, partial_range=partial_range)
    partial_suffix = (
        " 요청 기간 전체가 아닌 가용 데이터 구간만의 부분 집계 결과입니다."
        if partial_range is not None
        else ""
    )

    metric_cols = [i for i, c in enumerate(columns) if c in metrics]
    dim_cols = [i for i, c in enumerate(columns) if c not in metrics]
    if not metric_cols:
        return ""

    if not rows:
        return f"{lead}조건에 맞는 기록이 없습니다.{partial_suffix}".strip()

    if not dim_cols and len(rows) == 1:
        values, missing = [], []
        for i in metric_cols:
            name, unit = metrics[columns[i]]
            if rows[0][i] is None:
                missing.append(name)  # 기록이 없어 합계를 비운 칸 (0원과 구분, #46)
            else:
                values.append(f"{_topic(name)} {_value_text(rows[0][i], unit)}")
        sentences = []
        if values:
            sentences.append(f"{lead}{', '.join(values)}입니다.")
        if missing:
            head = "" if values else lead
            names = _topic(", ".join(missing))
            sentences.append(f"{head}{names} 조건에 맞는 기록이 없어 비워 두었습니다.")
        elif empty_reason == "NO_MATCH":
            sentences.append("조건에 맞는 기록이 없었습니다.")
        if partial_suffix:
            sentences.append(partial_suffix.strip())
        return " ".join(sentences)

    group = ", ".join(dimensions.get(columns[i], columns[i]) for i in dim_cols) or "구간"
    names = ", ".join(metrics[columns[i]][0] for i in metric_cols)
    sentence = f"{lead}{group}별 {_object(names)} {len(rows)}개 구간으로 나눠 표에 정리했습니다."
    if partial_suffix:
        sentence += partial_suffix
    if truncated:
        sentence += " 결과가 많아 앞부분만 표시했습니다."
    return sentence
