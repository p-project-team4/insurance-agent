"""보험 업무용 카탈로그에서 해석한 지표와 기간·그룹 조합의 컴파일 계약."""

import pytest
from insurance_common import Scope

pytest.importorskip("nl2sql_core.engine", reason="nl2sql_core 미설치 (pip install -e ../agent)")

SCOPE = Scope(allowed_join_sns=frozenset({101}))


@pytest.mark.parametrize(
    ("metric_ids", "date_type", "group"),
    [
        (["accident_count"], "accident_month", "accident_month"),
        (["claim_count"], "accident_month", None),
        (["claim_count", "accident_count"], "accident_month", "accident_month"),
        (["investigated_claim_count"], "accident_month", "payment_month"),
        (["investigated_claim_count"], "payment_month", "accident_month"),
        (["paid_amount_sum"], "accident_month", "payment_month"),
        (["paid_amount_sum"], "payment_month", "accident_month"),
    ],
)
def test_semantic_ir_compiles_with_independent_period_and_group(
    metric_ids: list[str], date_type: str, group: str | None
) -> None:
    from nl2sql_core.engine.compiler import compile_ir
    from semantic_layer.intent import InterpretedIntent, RecentMonths
    from semantic_layer.models import SemanticRequest
    from semantic_layer.service import INSURANCE_CATALOG, resolve

    request = SemanticRequest(question="최근 6개월 계약 검증용 모의 질의", target_id="101")
    intent = InterpretedIntent(
        status="RESOLVED",
        metrics=metric_ids,
        dimensions=[group] if group else [],
        time_dimension=date_type,
        time_expression=RecentMonths(kind="recent_months", value=6),
    )
    result = resolve(request, lambda *_: intent, catalog_dir=INSURANCE_CATALOG)
    assert result.status == "RESOLVED" and result.query_ir is not None
    compiled = compile_ir(result.query_ir, SCOPE)
    expected_columns = ([group] if group else []) + metric_ids
    assert list(compiled.columns) == expected_columns
    assert 101 in compiled.params and "202001" in compiled.params and "202006" in compiled.params
