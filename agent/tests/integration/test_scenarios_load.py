"""테스트 사례 CSV를 전처리해 임시 스키마(t05_)에 COPY 로 적재하고 SQL 로 사례를 확인한다.

사례 CSV(원본 형식 8개) -> preprocess -> COPY(빈 칸은 NULL). 적재기(T06b)는 따로 만든다.
여기서의 COPY 는 이 테스트 안에서만 쓴다.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from scenarios import SCENARIOS, write_scenario_csvs

from nl2sql_core.data.ddl import apply_ddl
from nl2sql_core.data.preprocess import preprocess
from nl2sql_core.data.schema import TABLES

pytestmark = pytest.mark.db

HELD = "pol_sn BETWEEN 900000801 AND 900000806"


@pytest.fixture(scope="module")
def processed(tmp_path_factory) -> tuple[Path, dict[str, int]]:
    base = tmp_path_factory.mktemp("load")
    counts = write_scenario_csvs(base / "raw")
    manifest = preprocess(base / "raw", base / "processed")
    rows = manifest.rows_by_table()
    assert {t: rows[t] for t in counts} == counts
    return base / "processed", rows


@pytest.fixture
def loaded(admin_conn: psycopg.Connection, processed) -> Iterator[psycopg.Connection]:
    path, _ = processed
    schema = f"t05_{uuid.uuid4().hex[:12]}"
    admin_conn.execute(f"CREATE SCHEMA {schema}")
    try:
        admin_conn.execute(f"SET search_path TO {schema}")
        apply_ddl(admin_conn)
        for t in TABLES:  # 부모 테이블이 먼저
            cols = ", ".join(t.db_column_names)
            # CSV 형식의 기본 NULL 은 따옴표 없는 빈 칸이다
            sql = f"COPY {t.name} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)"
            with admin_conn.cursor() as cur, cur.copy(sql) as copy:
                with open(path / t.csv_file, "rb") as f:
                    while chunk := f.read(1 << 16):
                        copy.write(chunk)
        yield admin_conn
    finally:
        admin_conn.execute("SET search_path TO public")
        admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def one(conn: psycopg.Connection, sql: str, *params):
    return conn.execute(sql, params).fetchall()


def held_live(conn, extra: str = "", month: str = "202006"):
    """유효기간 테이블로 202006 에 유효한 보유 계약 행 (801~806)."""
    return one(
        conn,
        "SELECT c.row_id, c.pol_sn, c.ins_ct_stat_cd, c.ct_efctv_dt, c.ct_rst_dt "
        "FROM sdb1_i_ct_cont c JOIN sdb1_i_ct_cont_valid v ON v.row_id = c.row_id "
        f"WHERE v.valid_start_ym <= %s AND v.valid_end_ym >= %s AND c.{HELD} {extra} "
        "ORDER BY c.row_id",
        month,
        month,
    )


def test_ten_tables_row_counts_match(loaded, processed):
    _, rows = processed
    assert len(rows) == len(TABLES) == 10
    for t in TABLES:
        assert one(loaded, f"SELECT count(*) FROM {t.name}")[0][0] == rows[t.name], t.name


def test_row_id_is_original_order(loaded, processed):
    _, rows = processed
    for t in TABLES:
        if t.parent is None:
            n = rows[t.name]
            got = one(
                loaded, f"SELECT min(row_id), max(row_id), count(DISTINCT row_id) FROM {t.name}"
            )
            assert got == [(1, n, n)], t.name


def test_blank_typ_loaded_as_null_pair(loaded):
    assert one(loaded, "SELECT count(*) FROM sdb1_i_pt_vctm WHERE join_sn = 0")[0][0] == 0
    both_null = one(
        loaded,
        "SELECT count(*) FROM sdb1_i_pt_vctm WHERE join_sn IS NULL AND join_sn_typ IS NULL",
    )[0][0]
    assert both_null == 18  # 손계산: 사례 5 의 3행 + 사례 7 의 14행 + 사례 9 의 1행
    assert (
        one(loaded, "SELECT count(*) FROM sdb1_i_pt_vctm WHERE join_sn IS NULL")[0][0] == both_null
    )


def test_outside_sample_victims_are_not_linked_by_join_sn(loaded):
    """표본 밖 피해자 3명(사고 5-1, 5-2, 5-3)은 JOIN_SN 이 NULL 이라 서로 이어지지 않는다."""
    accd = (90000501, 90000502, 90000503)
    victims = one(
        loaded,
        "SELECT accd_sn, join_sn FROM sdb1_i_pt_vctm WHERE accd_sn = ANY(%s) "
        "AND join_sn IS NULL ORDER BY accd_sn",
        list(accd),
    )
    assert victims == [(a, None) for a in accd]
    linked = one(
        loaded,
        "SELECT count(*) FROM sdb1_i_pt_vctm a JOIN sdb1_i_pt_vctm b ON a.join_sn = b.join_sn "
        "AND a.accd_sn <> b.accd_sn WHERE a.accd_sn = ANY(%s)",
        list(accd),
    )[0][0]
    # 같은 피해자 Z 만 사고 2건에서 연결된다 (a.accd 5-1 과 5-2, 양방향 2행)
    assert linked == 2
    # NULL 은 GROUP BY 에서는 한 묶음이므로 먼저 제외해야 한다
    grouped = one(
        loaded,
        "SELECT join_sn, count(DISTINCT accd_sn) FROM sdb1_i_pt_vctm "
        "WHERE accd_sn = ANY(%s) GROUP BY join_sn ORDER BY join_sn NULLS LAST",
        list(accd),
    )
    assert grouped[-1] == (None, 3)


def test_scenario_1_true_and_inflated_sum(loaded):
    true_sum = one(loaded, "SELECT sum(pmnt_amt) FROM sdb1_i_pt_pmntdtl WHERE accd_sn = 90000101")
    assert true_sum[0][0] == 1000
    inflated = one(
        loaded,
        "SELECT sum(d.pmnt_amt) FROM sdb1_i_pt_pmnt p JOIN sdb1_i_pt_pmntdtl d "
        "ON p.accd_sn = d.accd_sn AND p.req_sn = d.req_sn WHERE p.accd_sn = 90000101",
    )
    assert inflated[0][0] == 3000
    seven = one(
        loaded,
        "SELECT sum(d.pmnt_amt) FROM sdb1_i_pt_pmnt p JOIN sdb1_i_pt_pmntdtl d "
        "USING (accd_sn, req_sn, sctr_cd, pol_sn, vctm_sn, pmnt_resn_cd, pmnt_dt) "
        "WHERE p.accd_sn = 90000101",
    )
    assert seven[0][0] == 1000


def test_scenario_2_seven_key_join_still_inflates(loaded):
    sql = (
        "SELECT sum(d.pmnt_amt) FROM sdb1_i_pt_pmnt p JOIN sdb1_i_pt_pmntdtl d "
        "USING (accd_sn, req_sn, sctr_cd, pol_sn, vctm_sn, pmnt_resn_cd, pmnt_dt) "
        "WHERE p.accd_sn = 90000201"
    )
    assert one(loaded, sql)[0][0] == 1000
    assert (
        one(loaded, "SELECT sum(pmnt_amt) FROM sdb1_i_pt_pmntdtl WHERE accd_sn = 90000201")[0][0]
        == 500
    )


def test_scenario_3_exact_duplicates_kept_with_different_row_id(loaded):
    rows = one(
        loaded,
        "SELECT count(*), count(DISTINCT row_id), "
        "count(DISTINCT (accd_sn, req_sn, sctr_cd, pol_sn, vctm_sn, pmnt_resn_cd, pmnt_dt, "
        "pmnt_resn_dtl_cd, pmnt_dtl_sn, pmnt_amt)), sum(pmnt_amt) "
        "FROM sdb1_i_pt_pmntdtl WHERE accd_sn = 90000301",
    )
    assert rows == [(2, 2, 1, 1400)]
    exp = SCENARIOS["exact_duplicates"].expected
    assert (rows[0][0], rows[0][3]) == (exp["pmntdtl_rows"], exp["pmntdtl_sum_raw"])


def test_scenario_7_r1_counts(loaded):
    rows = one(
        loaded,
        "SELECT a.join_sn, count(*), count(DISTINCT a.accd_sn) FROM sdb1_i_pt_accd a "
        "WHERE a.accd_dt BETWEEN '201807' AND '202006' "
        "AND EXISTS (SELECT 1 FROM sdb1_i_pt_cont c WHERE c.accd_sn = a.accd_sn "
        "AND c.req_sn = a.req_sn AND c.ins_gbn_cd = '17') "
        "AND a.join_sn IN (9000701, 9000702, 9000703) GROUP BY a.join_sn ORDER BY a.join_sn",
    )
    assert rows == [(9000701, 5, 5), (9000702, 4, 4), (9000703, 5, 4)]


def test_scenario_8_held_contracts_via_valid_period_table(loaded):
    exp = SCENARIOS["held_contracts"].expected
    live = held_live(loaded)
    # 202006 에 유효한 행 7개, 증권 6개 (손계산: 7, 6)
    assert (len(live), len({r[1] for r in live})) == (7, 6)
    assert (len(live), len({r[1] for r in live})) == (
        exp["rows_ym_202006"],
        exp["policies_ym_202006"],
    )
    by_state: dict[str, set[int]] = {}
    for _, pol, stat, _, _ in live:
        by_state.setdefault(stat, set()).add(pol)
    # 정상(02) 4건, 해지(07) 2건, 실효(04) 1건. 803 은 정상과 해지 행이 같은 달에 함께 있다
    assert {k: len(v) for k, v in by_state.items()} == {"02": 4, "07": 2, "04": 1}
    assert len(by_state["02"]) == exp["normal_policies_202006"] == 4
    assert len(by_state["07"]) == exp["terminated_policies_202006"] == 2
    assert len(by_state["04"]) == exp["lapsed_policies_202006"] == 1
    # 같은 달 중복: 803 의 행 2개가 202006 에 모두 유효하다
    dup = exp["double_month_policy"]
    assert dup["month"] == "202006"
    p803 = [r for r in live if r[1] == dup["pol_sn"]]
    assert len(p803) == 2 and {r[2] for r in p803} == {"02", "07"}
    # 증권번호로 중복을 없애면 6건
    assert one(
        loaded,
        "SELECT count(DISTINCT c.pol_sn) FROM sdb1_i_ct_cont c "
        "JOIN sdb1_i_ct_cont_valid v USING (row_id) "
        f"WHERE v.valid_start_ym <= '202006' AND v.valid_end_ym >= '202006' AND c.{HELD}",
    ) == [(6,)]


def test_scenario_8_valid_periods_hand_computed(loaded):
    """805: 정상 201806~201906, 실효 201907~201908, 부활 후 정상 201909~202006 (구간 3개)."""
    rows = one(
        loaded,
        "SELECT c.ins_ct_stat_cd, v.valid_start_ym, v.valid_end_ym FROM sdb1_i_ct_cont c "
        "JOIN sdb1_i_ct_cont_valid v USING (row_id) WHERE c.pol_sn = 900000805 "
        "ORDER BY v.valid_start_ym",
    )
    assert rows == [
        ("02", "201806", "201906"),
        ("04", "201907", "201908"),
        ("02", "201909", "202006"),
    ]
    # 802: 정상 201806~201909, 해지 201910~202006 (행 2개, 각각 구간 1개)
    rows = one(
        loaded,
        "SELECT c.ins_ct_stat_cd, v.valid_start_ym, v.valid_end_ym FROM sdb1_i_ct_cont c "
        "JOIN sdb1_i_ct_cont_valid v USING (row_id) WHERE c.pol_sn = 900000802 "
        "ORDER BY v.valid_start_ym",
    )
    assert rows == [("02", "201806", "201909"), ("07", "201910", "202006")]
    # 12월 -> 1월에도 구간이 끊기지 않는다 (806 정상 201806~201905 한 구간)
    assert one(
        loaded,
        "SELECT count(*) FROM sdb1_i_ct_cont c JOIN sdb1_i_ct_cont_valid v USING (row_id) "
        "WHERE c.pol_sn = 900000806 AND c.ins_ct_stat_cd = '02'",
    ) == [(1,)]


def test_every_cont_row_is_valid_in_the_whole_scenario_range_or_part(loaded):
    # 부모 행마다 유효기간 행이 1개 이상 있고 데이터 기간을 벗어나지 않는다
    assert one(
        loaded,
        "SELECT count(*) FROM sdb1_i_ct_cont c WHERE NOT EXISTS "
        "(SELECT 1 FROM sdb1_i_ct_cont_valid v WHERE v.row_id = c.row_id)",
    ) == [(0,)]
    assert one(
        loaded, "SELECT min(valid_start_ym), max(valid_end_ym) FROM sdb1_i_ct_mgg_valid"
    ) == [("201806", "202006")]


def test_efctv_rst_999912_become_null_and_end_dt_keeps_999912(loaded):
    # 805: 실효 201907, 부활 201909 (이력 있음). 806: 실효 201906, 부활 없음 -> NULL
    rows = one(
        loaded,
        "SELECT pol_sn, ct_efctv_dt, ct_rst_dt FROM sdb1_i_ct_cont "
        "WHERE pol_sn IN (900000805, 900000806) AND ct_efctv_dt IS NOT NULL "
        "ORDER BY pol_sn, ct_efctv_dt, ct_rst_dt NULLS FIRST",
    )
    assert rows == [
        (900000805, "201907", None),
        (900000805, "201907", "201909"),
        (900000806, "201906", None),
    ]
    revived = one(
        loaded,
        f"SELECT count(DISTINCT pol_sn) FROM sdb1_i_ct_cont WHERE ct_rst_dt >= '201901' AND {HELD}",
    )
    assert revived == [(1,)]  # 999912 가 남아 있었다면 6건이 나왔을 것이다
    assert one(loaded, "SELECT count(*) FROM sdb1_i_ct_cont WHERE ct_efctv_dt = '999912'") == [(0,)]
    assert one(loaded, "SELECT count(*) FROM sdb1_i_ct_cont WHERE ct_trmnt_dt = '999912'") == [(0,)]
    end_999912 = one(loaded, "SELECT pol_sn FROM sdb1_i_ct_cont WHERE ct_end_dt = '999912'")
    assert (SCENARIOS["held_contracts"].expected["end_999912_policy"],) in end_999912
    # 해지월은 NULL 이어도 해지하지 않았다는 뜻이 아니다 (해지 여부는 계약 상태로 확인)
    assert (
        one(
            loaded,
            "SELECT count(*) FROM sdb1_i_ct_cont "
            "WHERE ins_ct_stat_cd = '07' AND ct_trmnt_dt IS NOT NULL",
        )[0][0]
        >= 1
    )


def test_loaded_checks_reject_bad_rows(loaded):
    with pytest.raises(errors.CheckViolation):
        loaded.execute(
            "INSERT INTO sdb1_i_pt_vctm (row_id, accd_sn, req_sn, vctm_sn, join_sn) "
            "VALUES (999999, 1, 1, 1, 0)"
        )
    with pytest.raises(errors.CheckViolation):
        loaded.execute(
            "INSERT INTO sdb1_i_ct_cont_valid VALUES (1, '201806', '202007')",
        )
