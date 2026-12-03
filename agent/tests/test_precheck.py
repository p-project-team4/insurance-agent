"""실행 전 검사 단위 테스트. DB 없이 돈다."""

from __future__ import annotations

from dataclasses import replace

from nl2sql_core.contracts import Period, QueryIR, Scope
from nl2sql_core.engine import compile_ir, precheck

SCOPE = Scope(allowed_join_sns=frozenset({9000101}))


def compiled():
    ir = QueryIR(
        subject="9000101",
        role="insured",
        metrics=["claim_count"],
        period=Period(start="2019-01", end="2019-12", date_type="accident_month"),
    )
    return compile_ir(ir, SCOPE)


def results(q, scope=SCOPE):
    ok, v = precheck(q, scope)
    return ok, {r["check"]: r["result"] for r in v}


def test_compiled_query_passes_all():
    ok, r = results(compiled())
    assert ok
    assert len(r) == 4 and set(r.values()) == {"통과"}


def test_not_select_fails():
    q = replace(compiled(), sql="DELETE FROM sdb1_i_pt_accd WHERE join_sn = %s")
    ok, r = results(q)
    assert not ok and r["읽기 전용 단일 SELECT"] == "실패"


def test_semicolon_fails():
    q = compiled()
    ok, r = results(replace(q, sql=q.sql + "; SELECT 1"))
    assert not ok and r["읽기 전용 단일 SELECT"] == "실패"


def test_table_not_allowed_fails():
    q = compiled()
    ok, r = results(replace(q, tables=frozenset({"pg_shadow"})))
    assert not ok and r["허용된 테이블만 사용"] == "실패"
    ok, r = results(replace(q, sql=q.sql + " AND x IN (SELECT 1 FROM sdb1_secret)"))
    assert not ok and r["허용된 테이블만 사용"] == "실패"


def test_placeholder_mismatch_fails():
    q = compiled()
    ok, r = results(replace(q, params=q.params[:-1]))
    assert not ok and r["자리표시와 값 개수 일치"] == "실패"


def test_target_condition_missing_fails():
    q = compiled()
    ok, r = results(replace(q, sql=q.sql.replace("join_sn = %s", "1 = %s")))
    assert not ok and r["대상자 조건과 권한 범위"] == "실패"


def test_target_not_in_params_fails():
    q = compiled()
    ok, r = results(replace(q, params=("201901", "201912")))
    assert not ok and r["대상자 조건과 권한 범위"] == "실패"


def test_target_out_of_scope_fails():
    ok, r = results(compiled(), Scope(allowed_join_sns=frozenset({1})))
    assert not ok and r["대상자 조건과 권한 범위"] == "실패"
