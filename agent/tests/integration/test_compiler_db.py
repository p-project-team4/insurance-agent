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


def _scenario_subjects() -> list[int]:
    return [9_000_000 + k * 100 + 1 for k in range(1, 15)]


def _counts(conn, subject: int, metric: str, role="insured") -> int | None:
    """None 은 조건에 맞는 행이 없어 DB 가 0줄을 돌려준 경우."""
    c, rows = run(conn, subject, [metric], role=role)
    assert c.columns == [metric] and len(rows) <= 1
    return rows[0][0] if rows else None


# 사례별 손계산 (피보험자 기준, 기간 2018-06 ~ 2020-06, 사고월 기준). 값 = (지급 건수, 부지급 건수)
# None 은 조건에 맞는 기록이 없어 0줄.
PAID_DENIED_INSURED = {
    9000101: (1, None),  # 한 청구에 01, 01, 02 (심사 기록 3줄) -> 지급 1건
    9000201: (1, None),  # 01 과 11(다른 코드) -> 11 은 세지 않는다
    9000301: (1, None),  # 같은 01 행이 2번(pmnt_times=2) -> 1건
    9000401: (1, 1),  # 01, 22, 22, 21, 03 -> 지급 1(01 만), 부지급 1(03 만), 같은 청구
    9000501: (1, None),  # 한 청구에 대인·대물 심사 기록 3줄 모두 01
    9000502: (1, None),
    9000504: (1, None),
    9000601: (3, None),  # 사고 하나에 청구 3개, 각각 01
    9000701: (5, None),
    9000702: (4, None),
    9000703: (5, None),  # (사고, 청구) 쌍 기준 5건
    9000801: (None, None),  # 청구 없음
    9000901: (None, None),  # 사고 행(PT_ACCD) 없음
    9000902: (1, None),
    9001001: (None, None),  # 12(미결)와 13(면책)뿐 -> 둘 다 세지 않는다
    9001101: (1, None),
    9001201: (2, None),  # 서로 다른 청구 2건
    9001301: (2, None),
    9001401: (1, 1),  # 05 에 01·12, 16 에 02·03 -> 지급 1, 부지급 1 (같은 청구)
}


@pytest.mark.parametrize("sn", sorted(PAID_DENIED_INSURED))
def test_paid_and_denied_count_hand_calculated(loaded, sn):
    paid, denied = PAID_DENIED_INSURED[sn]
    assert _counts(loaded, sn, "paid_count") == paid
    assert _counts(loaded, sn, "denied_count") == denied


def test_paid_count_by_role(loaded):
    # 사례 5: Z(9000503)는 피해자로만 나온다 -> 피보험자 기준 0줄, 피해자 기준 사고 2건
    assert _counts(loaded, 9000503, "paid_count", role="insured") is None
    assert _counts(loaded, 9000503, "paid_count", role="victim") == 2
    assert _counts(loaded, 9000503, "paid_count", role=None) == 2
    # X(9000501): 자기 청구 1건(피보험자) + Y 의 사고에서 피해자 1건 = 합집합 2건, 피해자만이면 1건
    assert _counts(loaded, 9000501, "paid_count", role="victim") == 1
    assert _counts(loaded, 9000501, "paid_count", role=None) == 2
    # 사례 11: 같은 청구의 피보험자이자 피해자여도 1건, 피해자만인 사람도 1건
    assert _counts(loaded, 9001101, "paid_count", role=None) == 1
    assert _counts(loaded, 9001102, "paid_count", role="victim") == 1
    # 부지급: 사례 4 는 어느 역할이든 1건, 사례 5 는 없다
    assert _counts(loaded, 9000401, "denied_count", role=None) == 1
    assert _counts(loaded, 9000503, "denied_count", role="victim") is None


def test_paid_and_denied_by_payment_month(loaded):
    # 사례 1: 심사 기록은 지급월 201910 에 2줄(01, 01), 201911 에 1줄(02) -> 월마다 같은 청구 1건
    kw = dict(date_type="payment_month", group_by=["payment_month"])
    _, rows = run(loaded, 9000101, ["paid_count"], **kw)
    assert rows == [("201910", 1), ("201911", 1)]
    _, rows = run(loaded, 9000101, ["denied_count"], **kw)
    assert rows == []
    # 사례 4: 지급(01)도 부지급(03)도 지급월 201909 (나머지 21·22 는 202001, 세지 않는다)
    _, rows = run(loaded, 9000401, ["paid_count"], **kw)
    assert rows == [("201909", 1)]
    _, rows = run(loaded, 9000401, ["denied_count"], **kw)
    assert rows == [("201909", 1)]


def test_insurance_type_group_hand_calculated(loaded):
    # 사례 1: 보험종류 16 한 가지
    _, rows = run(loaded, 9000101, ["paid_count"], group_by=["insurance_type"])
    assert rows == [("16", 1)]
    # 사례 11: 대인·대물 기록이 3줄이어도 같은 청구라 보험종류 17 에서 1건
    _, rows = run(loaded, 9001101, ["paid_count"], group_by=["insurance_type"])
    assert rows == [("17", 1)]
    # 사례 12: 서로 다른 청구 2건, 보험종류 05 와 16 에 한 건씩 (합 2 = 전체 2)
    c, rows = run(loaded, 9001201, ["paid_count"], group_by=["insurance_type"])
    assert c.columns == ["insurance_type", "paid_count"]
    assert rows == [("05", 1), ("16", 1)]
    # 사례 4: 부지급도 보험종류 16
    _, rows = run(loaded, 9000401, ["denied_count"], group_by=["insurance_type"])
    assert rows == [("16", 1)]
    # 보험종류 + 사고월 동시 그룹 (사례 1: 사고월 201910)
    c, rows = run(loaded, 9000101, ["paid_count"], group_by=["insurance_type", "accident_month"])
    assert c.columns == ["insurance_type", "accident_month", "paid_count"]
    assert rows == [("16", "201910", 1)]


def test_insurance_type_sum_can_exceed_total_for_one_claim(loaded):
    # 사례 14: 한 청구에 보험종류 05(01·12)와 16(02·03) 심사 기록이 함께 있다.
    sn = 9001401
    assert SCENARIOS["multi_insurance_type_claim"].expected["paid_count"] == 1
    total = _counts(loaded, sn, "paid_count")
    assert total == 1
    c, rows = run(loaded, sn, ["paid_count"], group_by=["insurance_type"])
    assert rows == [("05", 1), ("16", 1)]
    assert sum(r[1] for r in rows) == 2 > total  # 보험종류별 합이 전체보다 크다
    assert any("각 보험종류에 한 번씩" in r for r in c.applied_rules)  # 근거 문구가 따라붙는다
    # 부지급은 16 에만 있다 (05 의 12 는 세지 않는다)
    _, rows = run(loaded, sn, ["denied_count"], group_by=["insurance_type"])
    assert rows == [("16", 1)]
    # 보험종류로 묶지 않으면 규칙 문구가 없다
    c, _ = run(loaded, sn, ["paid_count"])
    assert not any("각 보험종류에 한 번씩" in r for r in c.applied_rules)


def test_insurance_type_group_executes(loaded):
    for sn in _scenario_subjects():
        for metric in ("paid_count", "denied_count", "investigated_claim_count"):
            c, rows = run(loaded, sn, [metric], group_by=["insurance_type"])
            assert c.columns == ["insurance_type", metric]
            assert all(isinstance(r[1], int) and r[1] >= 0 for r in rows)
            keys = [r[0] for r in rows]
            assert keys == sorted(keys, key=lambda k: (k is None, k))
    # 보험종류 + 사고월 동시 그룹도 오류 없이 실행된다
    c, rows = run(loaded, 9000101, ["paid_count"], group_by=["insurance_type", "accident_month"])
    assert c.columns == ["insurance_type", "accident_month", "paid_count"]
