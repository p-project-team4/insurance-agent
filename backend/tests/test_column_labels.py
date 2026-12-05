"""응답 표 컬럼명: 카탈로그 ID → 한국어 (프런트와 정한 규칙)."""

from __future__ import annotations

from query_service.column_labels import to_korean_columns
from query_service.service import to_response


def test_metric_and_dimension_ids_become_korean() -> None:
    cols = ["accident_month", "payment_month", "claim_count", "accident_count"]
    assert to_korean_columns(cols) == ["사고발생월", "지급월", "보험금 청구 건수", "보험 사고 건수"]


def test_amount_unit_goes_into_column_name() -> None:
    assert to_korean_columns(["paid_amount_sum"]) == ["기록된 보험금 지급액 합계(천원)"]


def test_unknown_columns_stay_as_is() -> None:
    assert to_korean_columns(["항목", "값", "x_col"]) == ["항목", "값", "x_col"]


def test_response_table_uses_korean_but_state_keeps_ids() -> None:
    state = {
        "status": "ANSWER",
        "columns": ["accident_month", "paid_amount_sum"],
        "rows": [["201901", 1200], ["201902", None]],
    }
    res = to_response(state)
    assert res.table.columns == ["사고발생월", "기록된 보험금 지급액 합계(천원)"]
    assert res.table.rows == [["201901", 1200], ["201902", None]]
    assert state["columns"] == ["accident_month", "paid_amount_sum"]  # 검증·로그는 ID 그대로
