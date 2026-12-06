"""Query IR -> SQL 컴파일러 단위 테스트. DB 없이 돈다."""

from __future__ import annotations

import itertools
import re

import pytest

from nl2sql_core.contracts import EngineStatus, Period, QueryIR, Scope
from nl2sql_core.engine import CompiledQuery, CompileError, compile_ir

SUBJECT = "9000101"
SCOPE = Scope(allowed_join_sns=frozenset({9000101, 9000102}))
METRICS = [
    "claim_count",
    "accident_count",
    "investigated_claim_count",
    "paid_amount_sum",
    "paid_count",
    "denied_count",
]
ROLES = ["insured", "victim", None]


def ir(**kw) -> QueryIR:
    kw.setdefault("subject", SUBJECT)
    kw.setdefault("metrics", ["claim_count"])
    kw.setdefault("period", Period(start="2019-01", end="2019-12", date_type="accident_month"))
    return QueryIR(**kw)


def period(date_type: str, start="2019-01", end="2019-12") -> Period:
    return Period(start=start, end=end, date_type=date_type)


VICTIM_SUB = (
    "SELECT v.accd_sn, v.req_sn FROM sdb1_i_pt_vctm v WHERE v.join_sn = %s AND v.join_sn_typ = '1'"
)
INSURED = "a.join_sn = %s AND a.join_sn_typ = '1'"
ACCD_PERIOD = " AND a.accd_dt BETWEEN %s AND %s"


# ---------------------------------------------------------------- 정확한 SQL (지표 4개)


def test_claim_count_insured_exact():
    c = compile_ir(ir(role="insured"), SCOPE)
    assert c.sql == (
        "SELECT COUNT(DISTINCT (a.accd_sn, a.req_sn)) AS claim_count "
        f"FROM sdb1_i_pt_accd a WHERE {INSURED}{ACCD_PERIOD} HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, "201901", "201912")
    assert c.columns == ["claim_count"]
    assert c.tables == frozenset({"sdb1_i_pt_accd"})


def test_accident_count_victim_exact():
    c = compile_ir(ir(metrics=["accident_count"], role="victim"), SCOPE)
    assert c.sql == (
        "SELECT COUNT(DISTINCT a.accd_sn) AS accident_count FROM sdb1_i_pt_accd a "
        f"WHERE (a.accd_sn, a.req_sn) IN ({VICTIM_SUB}){ACCD_PERIOD} HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, "201901", "201912")
    assert c.tables == frozenset({"sdb1_i_pt_accd", "sdb1_i_pt_vctm"})


def test_investigated_exact_role_none():
    c = compile_ir(ir(metrics=["investigated_claim_count"], role=None), SCOPE)
    assert c.sql == (
        "SELECT COUNT(DISTINCT (p.accd_sn, p.req_sn)) AS investigated_claim_count "
        "FROM sdb1_i_pt_pmnt p WHERE (p.accd_sn, p.req_sn) IN ("
        "SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a "
        f"WHERE (({INSURED}) OR (a.accd_sn, a.req_sn) IN ({VICTIM_SUB})){ACCD_PERIOD}) "
        "AND p.is_pmnt_invst = '1' HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, 9000101, "201901", "201912")
    assert c.tables == frozenset({"sdb1_i_pt_pmnt", "sdb1_i_pt_accd", "sdb1_i_pt_vctm"})


def test_paid_amount_exact_with_payment_period():
    c = compile_ir(
        ir(metrics=["paid_amount_sum"], role="insured", period=period("payment_month")), SCOPE
    )
    assert c.sql == (
        "SELECT CAST(SUM(p.pmnt_amt) AS BIGINT) AS paid_amount_sum FROM sdb1_i_pt_pmntdtl p "
        "WHERE (p.accd_sn, p.req_sn) IN (SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a "
        f"WHERE {INSURED}) AND p.pmnt_dt BETWEEN %s AND %s HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, "201901", "201912")
    assert c.tables == frozenset({"sdb1_i_pt_pmntdtl", "sdb1_i_pt_accd"})


def test_paid_amount_accident_period_filters_accident_set():
    c = compile_ir(ir(metrics=["paid_amount_sum"], role="victim"), SCOPE)
    assert c.sql == (
        "SELECT CAST(SUM(p.pmnt_amt) AS BIGINT) AS paid_amount_sum FROM sdb1_i_pt_pmntdtl p "
        "WHERE (p.accd_sn, p.req_sn) IN (SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a "
        f"WHERE (a.accd_sn, a.req_sn) IN ({VICTIM_SUB}){ACCD_PERIOD}) HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, "201901", "201912")


def test_group_by_month_exact():
    c = compile_ir(ir(metrics=["claim_count"], role="insured", group_by=["accident_month"]), SCOPE)
    assert c.sql == (
        "SELECT a.accd_dt AS accident_month, COUNT(DISTINCT (a.accd_sn, a.req_sn)) AS claim_count "
        f"FROM sdb1_i_pt_accd a WHERE {INSURED}{ACCD_PERIOD} "
        "GROUP BY a.accd_dt ORDER BY a.accd_dt"
    )
    assert c.columns == ["accident_month", "claim_count"]


def test_payment_month_group_exact():
    c = compile_ir(
        ir(metrics=["paid_amount_sum"], role="insured", period=period("payment_month"),
           group_by=["payment_month"]),
        SCOPE,
    )  # fmt: skip
    assert c.sql == (
        "SELECT p.pmnt_dt AS payment_month, CAST(SUM(p.pmnt_amt) AS BIGINT) AS paid_amount_sum "
        "FROM sdb1_i_pt_pmntdtl p WHERE (p.accd_sn, p.req_sn) IN ("
        f"SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a WHERE {INSURED}) "
        "AND p.pmnt_dt BETWEEN %s AND %s GROUP BY p.pmnt_dt ORDER BY p.pmnt_dt"
    )
    assert c.columns == ["payment_month", "paid_amount_sum"]


def test_accident_month_group_on_paid_joins_unique_accident_set():
    c = compile_ir(
        ir(metrics=["paid_amount_sum"], role="insured", group_by=["accident_month"]), SCOPE
    )
    # (accd_sn, req_sn)가 유일한 사고 집합과만 이어 붙이므로 행이 늘지 않는다
    assert c.sql == (
        "SELECT s.accd_dt AS accident_month, CAST(SUM(p.pmnt_amt) AS BIGINT) AS paid_amount_sum "
        "FROM sdb1_i_pt_pmntdtl p JOIN (SELECT a.accd_sn, a.req_sn, a.accd_dt "
        f"FROM sdb1_i_pt_accd a WHERE {INSURED}{ACCD_PERIOD}) s "
        "ON s.accd_sn = p.accd_sn AND s.req_sn = p.req_sn GROUP BY s.accd_dt ORDER BY s.accd_dt"
    )
    assert c.params == (9000101, "201901", "201912")
    assert "sdb1_i_pt_pmnt " not in c.sql


def test_investigated_accident_month_group_uses_same_join():
    c = compile_ir(
        ir(metrics=["investigated_claim_count"], role="insured", group_by=["accident_month"]),
        SCOPE,
    )
    assert c.sql == (
        "SELECT s.accd_dt AS accident_month, "
        "COUNT(DISTINCT (p.accd_sn, p.req_sn)) AS investigated_claim_count "
        "FROM sdb1_i_pt_pmnt p JOIN (SELECT a.accd_sn, a.req_sn, a.accd_dt "
        f"FROM sdb1_i_pt_accd a WHERE {INSURED}{ACCD_PERIOD}) s "
        "ON s.accd_sn = p.accd_sn AND s.req_sn = p.req_sn WHERE p.is_pmnt_invst = '1' "
        "GROUP BY s.accd_dt ORDER BY s.accd_dt"
    )


def test_group_keys_order_and_dedup():
    # group_by 순서 먼저, dimensions 중 새것만 뒤에
    c = compile_ir(
        ir(metrics=["paid_amount_sum"], role="insured", period=period("payment_month"),
           group_by=["payment_month"], dimensions=["payment_month"]),
        SCOPE,
    )  # fmt: skip
    assert c.columns == ["payment_month", "paid_amount_sum"]
    c = compile_ir(
        ir(metrics=["paid_amount_sum"], role="insured",
           group_by=["payment_month"], dimensions=["accident_month"]),
        SCOPE,
    )  # fmt: skip
    assert c.columns == ["payment_month", "accident_month", "paid_amount_sum"]
    assert c.sql.endswith("GROUP BY p.pmnt_dt, s.accd_dt ORDER BY p.pmnt_dt, s.accd_dt")


def test_dimensions_only_also_groups():
    c = compile_ir(ir(role="insured", dimensions=["accident_month"]), SCOPE)
    assert "GROUP BY a.accd_dt ORDER BY a.accd_dt" in c.sql


def test_two_metrics_same_table():
    c = compile_ir(ir(metrics=["accident_count", "claim_count"], role="insured"), SCOPE)
    assert c.sql.startswith(
        "SELECT COUNT(DISTINCT a.accd_sn) AS accident_count, "
        "COUNT(DISTINCT (a.accd_sn, a.req_sn)) AS claim_count FROM sdb1_i_pt_accd a"
    )
    assert c.columns == ["accident_count", "claim_count"]


def test_duplicate_metric_listed_once():
    c = compile_ir(ir(metrics=["claim_count", "claim_count"], role="insured"), SCOPE)
    assert c.columns == ["claim_count"]


def test_no_group_no_order_by():
    c = compile_ir(ir(role="insured"), SCOPE)
    assert "GROUP BY" not in c.sql and "ORDER BY" not in c.sql


def test_ungrouped_has_having_and_grouped_does_not():
    for m in METRICS:
        plain = compile_ir(ir(metrics=[m]), SCOPE)
        assert plain.sql.endswith(" HAVING COUNT(*) > 0")
        grouped = compile_ir(ir(metrics=[m], group_by=["accident_month"]), SCOPE)
        assert "HAVING" not in grouped.sql
    paid = compile_ir(
        ir(metrics=["paid_amount_sum"], role="insured", period=period("payment_month")), SCOPE
    )
    assert paid.sql.endswith("AND p.pmnt_dt BETWEEN %s AND %s HAVING COUNT(*) > 0")


def test_paid_count_exact():
    c = compile_ir(ir(metrics=["paid_count"], role="insured"), SCOPE)
    assert c.sql == (
        "SELECT COUNT(DISTINCT (p.accd_sn, p.req_sn)) AS paid_count "
        "FROM sdb1_i_pt_pmnt p WHERE (p.accd_sn, p.req_sn) IN ("
        f"SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a WHERE {INSURED}{ACCD_PERIOD}) "
        "AND p.pmnt_jdgmnt_cd IN ('01', '02') HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, "201901", "201912")
    assert c.columns == ["paid_count"]
    assert c.tables == frozenset({"sdb1_i_pt_pmnt", "sdb1_i_pt_accd"})
    assert any("여러" in r for r in c.applied_rules)


def test_denied_count_exact_payment_period():
    c = compile_ir(
        ir(metrics=["denied_count"], role="insured", period=period("payment_month")), SCOPE
    )
    assert c.sql == (
        "SELECT COUNT(DISTINCT (p.accd_sn, p.req_sn)) AS denied_count "
        "FROM sdb1_i_pt_pmnt p WHERE (p.accd_sn, p.req_sn) IN ("
        f"SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a WHERE {INSURED}) "
        "AND p.pmnt_jdgmnt_cd = '03' AND p.pmnt_dt BETWEEN %s AND %s HAVING COUNT(*) > 0"
    )
    assert c.params == (9000101, "201901", "201912")
    assert any("여러" in r for r in c.applied_rules)


def test_paid_and_denied_together_rejected():
    # 심사결과 조건이 서로 다르면 한 쿼리로 묶을 수 없다
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(metrics=["paid_count", "denied_count"], role="insured"), SCOPE)
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.RETRY, "RETRY_COMPILE_FAILED")


def test_insurance_type_group_exact():
    c = compile_ir(ir(metrics=["paid_count"], role="insured", group_by=["insurance_type"]), SCOPE)
    assert c.sql == (
        "SELECT p.ins_gbn_cd AS insurance_type, "
        "COUNT(DISTINCT (p.accd_sn, p.req_sn)) AS paid_count "
        "FROM sdb1_i_pt_pmnt p WHERE (p.accd_sn, p.req_sn) IN ("
        f"SELECT a.accd_sn, a.req_sn FROM sdb1_i_pt_accd a WHERE {INSURED}{ACCD_PERIOD}) "
        "AND p.pmnt_jdgmnt_cd IN ('01', '02') GROUP BY p.ins_gbn_cd ORDER BY p.ins_gbn_cd"
    )
    assert c.columns == ["insurance_type", "paid_count"]


def test_insurance_type_with_investigated_and_accident_month():
    c = compile_ir(
        ir(metrics=["investigated_claim_count"], role="insured",
           group_by=["insurance_type"], dimensions=["accident_month"]),
        SCOPE,
    )  # fmt: skip
    assert c.columns == ["insurance_type", "accident_month", "investigated_claim_count"]
    assert c.sql.endswith("GROUP BY p.ins_gbn_cd, s.accd_dt ORDER BY p.ins_gbn_cd, s.accd_dt")


MULTI_TYPE_RULE = "보험종류별 건수의 합이 전체 건수보다 클 수 있다"


def test_insurance_type_adds_dimension_rule_only_when_used():
    used = compile_ir(
        ir(metrics=["paid_count"], role="insured", group_by=["insurance_type"]), SCOPE
    )
    assert sum(MULTI_TYPE_RULE in r for r in used.applied_rules) == 1
    # 같은 차원을 group_by 와 dimensions 에 둘 다 써도 한 번만 들어간다
    twice = compile_ir(
        ir(metrics=["paid_count"], role="insured",
           group_by=["insurance_type"], dimensions=["insurance_type"]),
        SCOPE,
    )  # fmt: skip
    assert sum(MULTI_TYPE_RULE in r for r in twice.applied_rules) == 1
    for kw in ({}, {"group_by": ["accident_month"]}, {"group_by": ["payment_month"]}):
        c = compile_ir(ir(metrics=["paid_count"], role="insured", **kw), SCOPE)
        assert not any(MULTI_TYPE_RULE in r for r in c.applied_rules)


def test_insurance_type_rejected_for_non_review_table_metric_with_distinct_message():
    with pytest.raises(CompileError) as ei:
        compile_ir(
            ir(metrics=["paid_amount_sum"], role="insured", group_by=["insurance_type"]), SCOPE
        )
    assert ei.value.reason_code == "RETRY_COMPILE_FAILED"
    assert "지급심사 기준 지표에서만" in ei.value.message and "insurance_type" in ei.value.message


# ---------------------------------------------------------------- 모든 조합의 공통 성질

PERIODS = [
    period("accident_month"),
    period("payment_month"),
]


def _combos():
    for metric, role, p in itertools.product(METRICS, ROLES, PERIODS):
        if p.date_type == "payment_month" and metric in ("claim_count", "accident_count"):
            continue
        yield metric, role, p


@pytest.mark.parametrize("metric,role,p", list(_combos()))
def test_every_combo_has_scope_condition_and_is_deterministic(metric, role, p):
    q = ir(metrics=[metric], role=role, period=p)
    a = compile_ir(q, SCOPE)
    b = compile_ir(q.model_copy(deep=True), SCOPE)
    assert (a.sql, a.params) == (b.sql, b.params)
    assert "join_sn = %s" in a.sql
    assert "join_sn_typ = '1'" in a.sql
    assert a.sql.count("%s") == len(a.params)
    assert a.params[0] == 9000101
    assert a.sql.count(";") == 0
    assert a.applied_rules and a.columns == [metric]


@pytest.mark.parametrize("role", ROLES)
def test_paid_sql_never_touches_pmnt_table(role):
    for g in ([], ["payment_month"], ["accident_month"]):
        c = compile_ir(ir(metrics=["paid_amount_sum"], role=role, group_by=g), SCOPE)
        assert not re.search(r"sdb1_i_pt_pmnt\b(?!dtl)", c.sql)
        assert "sdb1_i_pt_pmnt" not in {t for t in c.tables if t != "sdb1_i_pt_pmntdtl"}
        assert any("pt_pmntdtl" in r for r in c.applied_rules)


def test_role_none_param_order_and_both_conditions():
    c = compile_ir(ir(role=None), SCOPE)
    assert c.params == (9000101, 9000101, "201901", "201912")
    assert c.sql.count("join_sn_typ = '1'") == 2


def test_period_conversion_and_single_month():
    c = compile_ir(ir(period=period("accident_month", "2018-06", "2018-06")), SCOPE)
    assert c.params[-2:] == ("201806", "201806")


def test_subject_allowed_second_value():
    c = compile_ir(ir(subject="9000102", role="insured"), SCOPE)
    assert c.params[0] == 9000102


def test_applied_rules_mention_refund_policy():
    c = compile_ir(ir(metrics=["paid_amount_sum"], role="insured"), SCOPE)
    assert any("환수" in r for r in c.applied_rules)
    assert any("사고발생월" in r for r in c.applied_rules)


# ---------------------------------------------------------------- IR 문자열은 SQL에 안 들어간다

EVIL = "1; DROP TABLE x"


def test_subject_text_never_in_sql():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(subject=EVIL), SCOPE)
    assert ei.value.status == EngineStatus.BLOCK
    assert EVIL not in str(ei.value) and "DROP" not in str(ei.value)


def test_unknown_metric_quote_not_in_sql_or_params():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(metrics=["claim_count'; DROP TABLE x;--"]), SCOPE)
    assert ei.value.status == EngineStatus.RETRY
    assert ei.value.reason_code == "RETRY_COMPILE_FAILED"


@pytest.mark.parametrize("field", ["group_by", "dimensions"])
def test_unknown_dimension_rejected(field):
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(**{field: ["x' OR '1'='1"]}), SCOPE)
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.RETRY, "RETRY_COMPILE_FAILED")


def test_valid_output_contains_only_catalog_words():
    c = compile_ir(ir(role=None, group_by=["accident_month"]), SCOPE)
    # 값은 자리표시로만 들어가므로 따옴표 리터럴은 '1' 하나뿐이다
    assert set(re.findall(r"'[^']*'", c.sql)) == {"'1'"}


# ---------------------------------------------------------------- 오류 -> 상태


def test_subject_not_numeric_block():
    for bad in ("abc", "", " 9000101", "-9000101", "9000101.0", "٩٠٠"):
        with pytest.raises(CompileError) as ei:
            compile_ir(ir(subject=bad), SCOPE)
        assert (ei.value.status, ei.value.reason_code) == (
            EngineStatus.BLOCK,
            "BLOCK_SCOPE_VIOLATION",
        )


def test_subject_too_long_digits_block():
    # 파이썬은 4300자리가 넘는 숫자 문자열을 int 로 바꾸면 ValueError 를 낸다.
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(subject="9" * 5000), Scope(allowed_join_sns=frozenset({1})))
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION")
    assert "9999" not in str(ei.value)


def test_subject_out_of_scope_block():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(subject="9000999"), SCOPE)
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION")
    assert "9000999" not in str(ei.value)


def test_no_period_clarify():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(period=None), SCOPE)
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.CLARIFY, "CLARIFY_NO_DATE_TYPE")


def test_empty_metrics_retry():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(metrics=[]), SCOPE)
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.RETRY, "RETRY_COMPILE_FAILED")


def test_unknown_metric_retry_message_has_id_only():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(metrics=["nope_count"], subject="9000101"), SCOPE)
    assert "nope_count" in str(ei.value)
    assert "9000101" not in str(ei.value)


@pytest.mark.parametrize(
    "kw",
    [
        # 기준 테이블이 다른 지표 조합
        {"metrics": ["claim_count", "paid_amount_sum"]},
        {"metrics": ["investigated_claim_count", "paid_amount_sum"]},
        {"metrics": ["paid_count", "paid_amount_sum"]},
        # 같은 지급심사 테이블이어도 고정 조건이 다른 지표 조합
        {"metrics": ["investigated_claim_count", "paid_count"]},
        {"metrics": ["paid_count", "denied_count"]},
        # 보험종류는 지급심사 테이블 기준 지표에서만
        {"metrics": ["paid_amount_sum"], "group_by": ["insurance_type"]},
        {"metrics": ["claim_count"], "group_by": ["insurance_type"]},
        {"metrics": ["accident_count"], "dimensions": ["insurance_type"]},
        # 사고 계열 지표에 지급월
        {"metrics": ["claim_count"], "group_by": ["payment_month"]},
        {"metrics": ["accident_count"], "dimensions": ["payment_month"]},
        {"metrics": ["claim_count"], "period": period("payment_month")},
        # 계약시작월은 미지원
        {"metrics": ["claim_count"], "period": period("contract_start_month")},
        {"metrics": ["paid_amount_sum"], "period": period("contract_start_month")},
    ],
)
def test_unsupported_combinations_retry(kw):
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(role="insured", **kw), SCOPE)
    assert (ei.value.status, ei.value.reason_code) == (EngineStatus.RETRY, "RETRY_COMPILE_FAILED")


def test_scope_checked_before_other_errors():
    with pytest.raises(CompileError) as ei:
        compile_ir(ir(subject="1", metrics=[], period=None), SCOPE)
    assert ei.value.status == EngineStatus.BLOCK


def test_compiled_query_is_immutable_and_typed():
    c = compile_ir(ir(role="insured"), SCOPE)
    assert isinstance(c, CompiledQuery)
    assert isinstance(c.params, tuple) and isinstance(c.tables, frozenset)
    with pytest.raises(AttributeError):
        c.sql = "x"  # type: ignore[misc]
