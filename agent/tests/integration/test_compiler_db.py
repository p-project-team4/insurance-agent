"""컴파일한 SQL을 가상 사례(scenarios.py)가 든 임시 스키마(t12_)에서 실행해 손계산 값과 맞춘다.

사례 번호 k, n 의 대상 번호는 9_000_000 + k*100 + n (scenarios.py 의 _j). 예: 사례 1 -> 9000101.
적재 방식은 test_scenarios_load.py 의 `loaded` 와 같다 (기존 테스트 파일은 고치지 않는다).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from scenarios import SCENARIOS, write_scenario_csvs

from nl2sql_core.contracts import Period, QueryIR, Scope
from nl2sql_core.data.ddl import apply_ddl
from nl2sql_core.data.preprocess import preprocess
from nl2sql_core.data.schema import TABLES
from nl2sql_core.engine import compile_ir

pytestmark = pytest.mark.db

ALL_SNS = frozenset(range(9_000_000, 9_002_000))  # 사례 인물 전체
SCOPE = Scope(allowed_join_sns=ALL_SNS)


@pytest.fixture(scope="module")
def processed(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("t12load")
    write_scenario_csvs(base / "raw")
    preprocess(base / "raw", base / "processed")
    return base / "processed"


@pytest.fixture
def loaded(admin_conn: psycopg.Connection, processed: Path) -> Iterator[psycopg.Connection]:
    schema = f"t12_{uuid.uuid4().hex[:12]}"
    admin_conn.execute(f"CREATE SCHEMA {schema}")
    try:
        admin_conn.execute(f"SET search_path TO {schema}")
        apply_ddl(admin_conn)
        for t in TABLES:
            cols = ", ".join(t.db_column_names)
            sql = f"COPY {t.name} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)"
            with admin_conn.cursor() as cur, cur.copy(sql) as copy:
                with open(processed / t.csv_file, "rb") as f:
                    while chunk := f.read(1 << 16):
                        copy.write(chunk)
        yield admin_conn
    finally:
        admin_conn.execute("SET search_path TO public")
        admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def run(conn, subject: int, metrics, role="insured", date_type="accident_month",
        start="2018-06", end="2020-06", group_by=(), dimensions=()):  # fmt: skip
    ir = QueryIR(
        subject=str(subject),
        role=role,
        metrics=list(metrics),
        period=Period(start=start, end=end, date_type=date_type),
        group_by=list(group_by),
        dimensions=list(dimensions),
    )
    c = compile_ir(ir, SCOPE)
    rows = conn.execute(c.sql, c.params).fetchall()
    return c, [tuple(r) for r in rows]


def test_paid_sum_not_inflated_scenario_1(loaded):
    # 사례 1(9000101): PMNTDTL 금액 100+200+300+400 = 1000. PMNT 3행과 JOIN 하면 3000 으로 부푼다.
    sj = SCENARIOS["multi_payment"]
    assert sj.expected["true_sum"] == 1000
    _, rows = run(loaded, 9000101, ["paid_amount_sum"], role="insured")
    assert rows == [(1000,)]
    _, rows = run(loaded, 9000101, ["paid_amount_sum"], role=None)  # 피보험자=피해자여도 한 번만
    assert rows == [(1000,)]


def test_paid_sum_not_inflated_scenario_2(loaded):
    # 사례 2(9000201): PMNT 2행(심사결과만 다름), PMNTDTL 1행 500 -> 500 (7컬럼 JOIN 은 1000)
    _, rows = run(loaded, 9000201, ["paid_amount_sum"])
    assert rows == [(500,)]


def test_paid_sum_by_payment_month(loaded):
    # 사례 1: 201910 = 100+200+300 = 600, 201911 = 400. 지급월 오름차순.
    c, rows = run(
        loaded, 9000101, ["paid_amount_sum"], date_type="payment_month", group_by=["payment_month"]
    )
    assert c.columns == ["payment_month", "paid_amount_sum"]
    assert rows == [("201910", 600), ("201911", 400)]
    # 지급월 기간으로 201911 만: 400
    _, rows = run(
        loaded, 9000101, ["paid_amount_sum"], date_type="payment_month", start="2019-11",
        end="2019-11",
    )  # fmt: skip
    assert rows == [(400,)]


def test_refund_amounts_summed_as_recorded(loaded):
    # 사례 4(9000401): 1200 + (-300) + 400 + 500 + 0 = 1800 (기록된 금액 그대로).
    # 지급월별: 201909 = 1200 + 0 = 1200, 202001 = -300 + 400 + 500 = 600
    _, rows = run(loaded, 9000401, ["paid_amount_sum"])
    assert rows == [(1800,)]
    _, rows = run(
        loaded, 9000401, ["paid_amount_sum"], date_type="payment_month", group_by=["payment_month"]
    )
    assert rows == [("201909", 1200), ("202001", 600)]


def test_exact_duplicate_rows_are_summed_as_recorded(loaded):
    # 사례 3(9000301): PMNTDTL 700 이 완전히 같은 행으로 2번 -> 기록된 대로 1400 (중복 제거 안 함).
    # 중복 행을 어떻게 볼지는 사용자 결정 사항이다 (보고서 참고).
    assert SCENARIOS["exact_duplicates"].expected["pmntdtl_sum_raw"] == 1400
    _, rows = run(loaded, 9000301, ["paid_amount_sum"])
    assert rows == [(1400,)]


def test_three_requests_one_accident(loaded):
    # 사례 6(9000601): 사고 1건에 청구 3건, 지급 100+200+300 = 600
    _, rows = run(loaded, 9000601, ["claim_count", "accident_count"])
    assert rows == [(3, 1)]
    _, rows = run(loaded, 9000601, ["paid_amount_sum"])
    assert rows == [(600,)]


def test_victim_role_counts(loaded):
    # 사례 5: X=9000501(사고 5,1 의 피보험자), Y=9000502(5,2 의 피보험자), Z=9000503.
    # 사고 5,1 의 피해자: 0, Y, Z / 사고 5,2 의 피해자: 0, X, Z
    # Z: 피보험자 0건, 피해자 2건 (사고 5,1 과 5,2) -> 역할 없음 2건
    _, rows = run(loaded, 9000503, ["claim_count"], role="insured")
    assert rows == []  # 조건에 맞는 행이 없으면 DB 가 0줄을 준다 (HAVING COUNT(*) > 0)
    _, rows = run(loaded, 9000503, ["claim_count"], role="victim")
    assert rows == [(2,)]
    _, rows = run(loaded, 9000503, ["claim_count"], role=None)
    assert rows == [(2,)]
    # X: 피보험자 1건(5,1), 피해자 1건(5,2) -> 역할 없음 2건
    for role, n in (("insured", 1), ("victim", 1), (None, 2)):
        _, rows = run(loaded, 9000501, ["claim_count"], role=role)
        assert rows == [(n,)], role
    # 사고 단위 지급: Z 의 사고 2건 전체 지급 = (100+200+300) + (400+500+600) = 2100
    _, rows = run(loaded, 9000503, ["paid_amount_sum"], role="victim")
    assert rows == [(2100,)]
    # Z 는 피보험자로는 사고가 없다 -> 조건에 맞는 행 0개 -> 0줄
    _, rows = run(loaded, 9000503, ["paid_amount_sum"], role="insured")
    assert rows == []


def test_role_none_does_not_double_count(loaded):
    # 사례 1(9000101)은 같은 청구의 피보험자이면서 피해자 1번 -> 합집합이라 1건
    _, rows = run(loaded, 9000101, ["claim_count"], role=None)
    assert rows == [(1,)]
    # 사례 11: 9000111 은 피보험자이자 피해자 3번, 9000112 는 피해자 1번만 -> 각 1건
    for sn in (9001101, 9001102):
        _, rows = run(loaded, sn, ["claim_count"], role=None)
        assert rows == [(1,)], sn
    # 사례 11의 사고 지급 = 900 + 400 + 250 = 1550 (피해자 9001102 로 봐도 사고 전체)
    _, rows = run(loaded, 9001102, ["paid_amount_sum"], role="victim")
    assert rows == [(1550,)]


def test_monthly_group_and_order(loaded):
    # 사례 7-1(9000701): 사고월 201807, 201810, 201901, 201905, 202006 각 1건 (오름차순)
    c, rows = run(loaded, 9000701, ["accident_count"], group_by=["accident_month"])
    assert c.columns == ["accident_month", "accident_count"]
    assert rows == [("201807", 1), ("201810", 1), ("201901", 1), ("201905", 1), ("202006", 1)]
    # 사례 7-3(9000703): 201809 에 청구 2개(REQ 1, 2), 나머지 사고월 각 1개
    _, rows = run(loaded, 9000703, ["claim_count", "accident_count"], group_by=["accident_month"])
    assert rows == [("201809", 2, 1), ("201909", 1, 1), ("202002", 1, 1), ("202006", 1, 1)]
    # 기간 2018-07 ~ 2019-12 로 줄이면 201809 와 201909 만: 청구 2 + 1 = 3
    _, rows = run(loaded, 9000703, ["claim_count"], start="2018-07", end="2019-12")
    assert rows == [(3,)]
    _, rows = run(loaded, 9000703, ["accident_count"], start="2018-07", end="2019-12")
    assert rows == [(2,)]


def test_paid_by_accident_month_does_not_inflate(loaded):
    # 사례 13(9001301): 사고 201911 에 지급 100, 201912 에 지급 100
    _, rows = run(loaded, 9001301, ["paid_amount_sum"], group_by=["accident_month"])
    assert rows == [("201911", 100), ("201912", 100)]
    # 사례 12(9001201): 같은 사고월 201912 에 사고 2개, 지급 300 + 400 = 700 (한 줄로 합쳐짐)
    _, rows = run(loaded, 9001201, ["paid_amount_sum"], group_by=["accident_month"])
    assert rows == [("201912", 700)]
    # 사례 1 에 사고월과 지급월을 같이 묶어도 부풀지 않는다: 합 1000
    c, rows = run(
        loaded, 9000101, ["paid_amount_sum"], group_by=["accident_month", "payment_month"]
    )
    assert sorted(rows) == [("201910", "201910", 600), ("201910", "201911", 400)]
    assert sum(r[-1] for r in rows) == 1000


def test_investigated_claim_count(loaded):
    # 데이터의 지급조사 여부는 모두 '0'. 사례 6 의 REQ 2 한 건만 '1' 로 바꿔 센다 (임시 스키마).
    sn = 9000601
    _, rows = run(loaded, sn, ["investigated_claim_count"])
    assert rows == []  # 지급조사 행이 없다 -> 0줄
    acc = 90_000_000 + 6 * 100 + 1
    loaded.execute(
        "UPDATE sdb1_i_pt_pmnt SET is_pmnt_invst = '1' WHERE accd_sn = %s AND req_sn = 2", (acc,)
    )
    _, rows = run(loaded, sn, ["investigated_claim_count"])
    assert rows == [(1,)]
    # 사례 1: PMNT 3행(같은 청구)을 모두 '1' 로 -> 청구 건수는 1 (행 수 3 이 아님)
    loaded.execute("UPDATE sdb1_i_pt_pmnt SET is_pmnt_invst = '1' WHERE accd_sn = 90000101")
    _, rows = run(loaded, 9000101, ["investigated_claim_count"])
    assert rows == [(1,)]
    # 지급월별: 201910 에 PMNT 2행, 201911 에 1행, 모두 같은 청구 -> 월마다 1
    _, rows = run(
        loaded, 9000101, ["investigated_claim_count"], date_type="payment_month",
        group_by=["payment_month"],
    )  # fmt: skip
    assert rows == [("201910", 1), ("201911", 1)]


def test_unlinked_claim_not_counted_without_accd_row(loaded):
    # 사례 9: 9000901 의 청구는 PT_ACCD 행이 없다 -> 사고 집합에 안 잡혀 조건에 맞는 행이 없어 0줄.
    # 9000902 는 PT_ACCD 행이 있어 지급 600 (지급월 202001)
    _, rows = run(loaded, 9000901, ["claim_count"])
    assert rows == []
    _, rows = run(loaded, 9000901, ["paid_amount_sum"])
    assert rows == []
    _, rows = run(loaded, 9000902, ["paid_amount_sum"])
    assert rows == [(600,)]


def test_all_metrics_and_roles_execute(loaded):
    # 자리표시와 params 개수가 맞는지(실행 성공) 모든 지표·역할에서 확인
    for metric in ("claim_count", "accident_count", "investigated_claim_count", "paid_amount_sum"):
        for role in ("insured", "victim", None):
            c, rows = run(loaded, 9000101, [metric], role=role)
            assert len(rows) <= 1 and len(c.columns) == 1
