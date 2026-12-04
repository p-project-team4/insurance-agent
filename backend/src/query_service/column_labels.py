"""응답 표의 컬럼 ID → 화면에 보일 한국어 컬럼명.

엔진(nl2sql_core)은 표 컬럼을 카탈로그 ID 그대로 준다 (claim_count, accident_month ...).
결과 검증·감사 로그는 ID로 하고, 응답(QueryResponse.table)을 만들 때만 한국어로 바꾼다.

이름은 시맨틱 레이어 보험 카탈로그(semantic_layer/insurance_catalog/*.yaml)의 name을 쓴다.
프런트와 정한 규칙 (2026-12-05, 관우님):
- 컬럼명은 한국어, 금액 단위는 컬럼명에 넣는다 → "기록된 보험금 지급액 합계(천원)"
- 건수(unit: 건)는 단위를 붙이지 않는다 → "보험금 청구 건수"
카탈로그에 없는 컬럼(mock 엔진의 "항목", "값" 등)은 그대로 둔다.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache

# 컬럼명에 붙이지 않는 단위
UNITS_WITHOUT_SUFFIX = frozenset({"건"})


@lru_cache(maxsize=1)
def column_labels() -> dict[str, str]:
    """카탈로그를 한 번 읽어 {ID: 한국어 이름} 표를 만든다."""
    from semantic_layer.service import INSURANCE_CATALOG, load_catalog

    catalog = load_catalog(INSURANCE_CATALOG)
    labels = {d_id: d.name for d_id, d in catalog.dimensions.items()}
    for m_id, m in catalog.metrics.items():
        unit = getattr(m, "unit", None)
        labels[m_id] = m.name if not unit or unit in UNITS_WITHOUT_SUFFIX else f"{m.name}({unit})"
    return labels


def to_korean_columns(columns: Sequence[str]) -> list[str]:
    labels = column_labels()
    return [labels.get(c, c) for c in columns]
