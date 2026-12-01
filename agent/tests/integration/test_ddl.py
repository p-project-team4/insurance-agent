from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors

from nl2sql_core.data.ddl import apply_ddl, read_ddl
from nl2sql_core.data.schema import TABLES, YM_MONTHS

pytestmark = pytest.mark.db

EXPECTED_INDEXES = {
    "sdb1_i_ct_rlps": {("join_sn",), ("pol_sn",)},
    "sdb1_i_ct_cont": {("pol_sn",)},
    "sdb1_i_ct_mgg": {("join_sn",), ("pol_sn",)},
    "sdb1_i_pt_accd": {("join_sn",), ("accd_dt",)},
    "sdb1_i_pt_cont": {("accd_sn", "req_sn"), ("pol_sn",)},
    "sdb1_i_pt_pmnt": {("accd_sn", "req_sn"), ("pol_sn",), ("pmnt_dt",)},
    "sdb1_i_pt_pmntdtl": {("accd_sn", "req_sn"), ("pol_sn",), ("pmnt_dt",)},
    "sdb1_i_pt_vctm": {("join_sn",)},
}


@pytest.fixture
def schema(admin_conn: psycopg.Connection) -> Iterator[str]:
    name = f"t04_{uuid.uuid4().hex[:12]}"
    admin_conn.execute(f"CREATE SCHEMA {name}")
    admin_conn.execute(f"SET search_path TO {name}")
    try:
        yield name
    finally:
        admin_conn.execute("SET search_path TO public")
        admin_conn.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")


@pytest.fixture
def applied(admin_conn: psycopg.Connection, schema: str) -> str:
    apply_ddl(admin_conn)
    return schema


def _tables(conn: psycopg.Connection, schema: str) -> set[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = %s AND table_type = 'BASE TABLE'",
        (schema,),
    ).fetchall()
    return {r[0] for r in rows}


def test_creates_exactly_ten_tables(admin_conn, applied):
    assert len(TABLES) == 10
    assert _tables(admin_conn, applied) == {t.name for t in TABLES}


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
def test_columns_match_schema(admin_conn, applied, table):
    rows = admin_conn.execute(
        "SELECT column_name, data_type, character_maximum_length, is_nullable "
        "FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
        "ORDER BY ordinal_position",
        (applied, table.name),
    ).fetchall()
    actual = [(n, t, ln, nl == "YES") for n, t, ln, nl in rows]
    pg_types = {"bigint": "bigint"}
    expected = [
        (
            c.db_name,
            pg_types.get(c.kind, "character varying"),
            c.max_length,
            c.nullable,
        )
        for c in table.columns
    ]
    assert actual == expected
    assert actual[0][0] == "row_id"


def test_no_ym_columns_left(admin_conn, applied):
    n = admin_conn.execute(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = %s AND column_name LIKE 'ym\\_%%'",
        (applied,),
    ).fetchone()[0]
    assert n == 0


def test_row_id_is_plain_pk_not_identity(admin_conn, applied):
    for t in TABLES:
        row = admin_conn.execute(
            "SELECT c.is_identity, c.column_default, tc.constraint_type "
            "FROM information_schema.columns c "
            "JOIN information_schema.key_column_usage k ON k.table_schema = c.table_schema "
            " AND k.table_name = c.table_name AND k.column_name = c.column_name "
            "JOIN information_schema.table_constraints tc "
            " ON tc.constraint_name = k.constraint_name AND tc.table_schema = k.table_schema "
            "WHERE c.table_schema = %s AND c.table_name = %s AND c.column_name = 'row_id'",
            (applied, t.name),
        ).fetchone()
        if t.parent is None:
            assert row == ("NO", None, "PRIMARY KEY"), t.name
        else:  # 유효기간 테이블은 (row_id, valid_start_ym) 복합 PK
            assert row[0] == "NO" and row[1] is None, t.name


def test_valid_tables_primary_key(admin_conn, applied):
    rows = admin_conn.execute(
        "SELECT cl.relname, array_agg(a.attname ORDER BY k.ord) "
        "FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "JOIN pg_class cl ON cl.oid = c.conrelid "
        "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
        "WHERE n.nspname = %s AND c.contype = 'p' AND cl.relname LIKE '%%\\_valid' "
        "GROUP BY cl.relname, c.oid",
        (applied,),
    ).fetchall()
    assert {(r[0], tuple(r[1])) for r in rows} == {
        ("sdb1_i_ct_cont_valid", ("row_id", "valid_start_ym")),
        ("sdb1_i_ct_mgg_valid", ("row_id", "valid_start_ym")),
    }


def test_exactly_two_foreign_keys(admin_conn, applied):
    rows = admin_conn.execute(
        "SELECT cl.relname, a.attname, rc.relname, ra.attname "
        "FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "JOIN pg_class cl ON cl.oid = c.conrelid JOIN pg_class rc ON rc.oid = c.confrelid "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
        "JOIN pg_attribute ra ON ra.attrelid = c.confrelid AND ra.attnum = c.confkey[1] "
        "WHERE n.nspname = %s AND c.contype = 'f'",
        (applied,),
    ).fetchall()
    assert sorted(rows) == [
        ("sdb1_i_ct_cont_valid", "row_id", "sdb1_i_ct_cont", "row_id"),
        ("sdb1_i_ct_mgg_valid", "row_id", "sdb1_i_ct_mgg", "row_id"),
    ]


def test_unique_constraints(admin_conn, applied):
    rows = admin_conn.execute(
        "SELECT cl.relname, array_agg(a.attname ORDER BY k.ord) "
        "FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "JOIN pg_class cl ON cl.oid = c.conrelid "
        "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
        "WHERE n.nspname = %s AND c.contype = 'u' GROUP BY cl.relname, c.oid",
        (applied,),
    ).fetchall()
    assert {(r[0], tuple(r[1])) for r in rows} == {
        ("sdb1_i_pt_accd", ("accd_sn", "req_sn")),
        ("sdb1_i_pt_vctm", ("accd_sn", "req_sn", "vctm_sn")),
    }


def test_secondary_indexes(admin_conn, applied):
    rows = admin_conn.execute(
        "SELECT cl.relname, array_agg(a.attname ORDER BY k.ord) "
        "FROM pg_index i JOIN pg_class cl ON cl.oid = i.indrelid "
        "JOIN pg_namespace n ON n.oid = cl.relnamespace "
        "CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
        "WHERE n.nspname = %s AND NOT i.indisprimary "
        "AND NOT EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conindid = i.indexrelid) "
        "GROUP BY cl.relname, i.indexrelid",
        (applied,),
    ).fetchall()
    actual: dict[str, set[tuple[str, ...]]] = {}
    for rel, cols in rows:
        actual.setdefault(rel, set()).add(tuple(cols))
    assert actual == EXPECTED_INDEXES


def test_table_comments(admin_conn, applied):
    for t in TABLES:
        c = admin_conn.execute(
            "SELECT obj_description((quote_ident(%s) || '.' || quote_ident(%s))::regclass)",
            (applied, t.name),
        ).fetchone()[0]
        assert c is not None and t.korean_name in c, t.name


# ---- 제약 동작 ----

_next_id = itertools.count(1)


def _ins(conn, table, **vals):
    vals.setdefault("row_id", next(_next_id))
    cols = ", ".join(vals)
    ph = ", ".join(["%s"] * len(vals))
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({ph})", list(vals.values()))


def _count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_full_duplicates_allowed_with_different_row_id(admin_conn, applied):
    for i in (1, 2):
        _ins(admin_conn, "sdb1_i_ct_rlps", row_id=i, join_sn=1, pol_sn=1)
        _ins(admin_conn, "sdb1_i_pt_pmnt", row_id=i, accd_sn=1, req_sn=1, pol_sn=1, vctm_sn=1)
        _ins(
            admin_conn,
            "sdb1_i_pt_pmntdtl",
            row_id=i,
            accd_sn=1,
            req_sn=1,
            pol_sn=1,
            vctm_sn=1,
            pmnt_amt=5,
        )
    for t in ("sdb1_i_ct_rlps", "sdb1_i_pt_pmnt", "sdb1_i_pt_pmntdtl"):
        assert _count(admin_conn, t) == 2


def test_row_id_must_be_unique_positive_and_present(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_ct_rlps", row_id=1, join_sn=1, pol_sn=1)
    with pytest.raises(errors.UniqueViolation):
        _ins(admin_conn, "sdb1_i_ct_rlps", row_id=1, join_sn=2, pol_sn=2)
    for bad in (0, -1):
        with pytest.raises(errors.CheckViolation):
            _ins(admin_conn, "sdb1_i_ct_rlps", row_id=bad, join_sn=1, pol_sn=1)
    with pytest.raises(errors.NotNullViolation):
        _ins(admin_conn, "sdb1_i_ct_rlps", row_id=None, join_sn=1, pol_sn=1)


def test_row_id_can_be_inserted_explicitly_large(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_ct_mgg", row_id=2_000_000_000_000, join_sn=1, pol_sn=1)
    assert _count(admin_conn, "sdb1_i_ct_mgg") == 1


def test_accd_unique(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_pt_accd", join_sn=1, accd_sn=1, req_sn=1)
    with pytest.raises(errors.UniqueViolation):
        _ins(admin_conn, "sdb1_i_pt_accd", join_sn=2, accd_sn=1, req_sn=1)
    _ins(admin_conn, "sdb1_i_pt_accd", join_sn=1, accd_sn=1, req_sn=2)


def test_vctm_unique(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_pt_vctm", accd_sn=1, req_sn=1, vctm_sn=1, join_sn=1, join_sn_typ="1")
    with pytest.raises(errors.UniqueViolation):
        _ins(
            admin_conn, "sdb1_i_pt_vctm", accd_sn=1, req_sn=1, vctm_sn=1, join_sn=2, join_sn_typ="1"
        )
    _ins(admin_conn, "sdb1_i_pt_vctm", accd_sn=1, req_sn=1, vctm_sn=2, join_sn=1, join_sn_typ="1")


def test_month_special_999912_kept_in_end_dt_and_other_months(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_ct_cont", pol_sn=1, ct_end_dt="999912", ct_st_dt="210002")
    v = admin_conn.execute("SELECT ct_end_dt, ct_st_dt FROM sdb1_i_ct_cont").fetchone()
    assert v == ("999912", "210002")
    _ins(admin_conn, "sdb1_i_pt_cont", accd_sn=1, req_sn=1, pol_sn=1, ct_end_dt="999912")
    _ins(admin_conn, "sdb1_i_pt_accd", join_sn=1, accd_sn=1, req_sn=1, accd_dt="999912")


@pytest.mark.parametrize("col", ["ct_efctv_dt", "ct_rst_dt", "ct_trmnt_dt"])
def test_cont_no_999912_in_efctv_rst_trmnt(admin_conn, applied, col):
    with pytest.raises(errors.CheckViolation):
        _ins(admin_conn, "sdb1_i_ct_cont", pol_sn=1, **{col: "999912"})
    _ins(admin_conn, "sdb1_i_ct_cont", pol_sn=1, **{col: "201907"})
    _ins(admin_conn, "sdb1_i_ct_cont", pol_sn=1, **{col: None})
    assert _count(admin_conn, "sdb1_i_ct_cont") == 2


@pytest.mark.parametrize("bad", ["202013", "202000", "20201", "2020-1", "abcdef"])
def test_month_bad_values_rejected(admin_conn, applied, bad):
    with pytest.raises(errors.CheckViolation):
        _ins(admin_conn, "sdb1_i_ct_cont", pol_sn=1, ct_st_dt=bad)
    with pytest.raises(errors.CheckViolation):
        _ins(admin_conn, "sdb1_i_pt_accd", join_sn=1, accd_sn=1, req_sn=1, accd_dt=bad)


def test_pmnt_amt_negative_and_zero(admin_conn, applied):
    for i, amt in enumerate((-100, 0, 7)):
        _ins(
            admin_conn,
            "sdb1_i_pt_pmntdtl",
            accd_sn=i,
            req_sn=1,
            pol_sn=1,
            vctm_sn=1,
            pmnt_amt=amt,
        )
    got = admin_conn.execute("SELECT pmnt_amt FROM sdb1_i_pt_pmntdtl ORDER BY accd_sn").fetchall()
    assert [r[0] for r in got] == [-100, 0, 7]


def test_code_keeps_leading_zero(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_ct_rlps", join_sn=1, pol_sn=1, sctr_cd="01", ct_in_rltn_cd="02")
    assert admin_conn.execute("SELECT sctr_cd, ct_in_rltn_cd FROM sdb1_i_ct_rlps").fetchone() == (
        "01",
        "02",
    )


def test_vctm_outside_sample_is_null_both(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_pt_vctm", accd_sn=1, req_sn=1, vctm_sn=1, join_sn=None)
    _ins(admin_conn, "sdb1_i_pt_vctm", accd_sn=1, req_sn=1, vctm_sn=2, join_sn=None)
    rows = admin_conn.execute("SELECT join_sn, join_sn_typ FROM sdb1_i_pt_vctm").fetchall()
    assert rows == [(None, None), (None, None)]
    # NULL 은 서로 연결되지 않는다
    n = admin_conn.execute(
        "SELECT count(*) FROM sdb1_i_pt_vctm a JOIN sdb1_i_pt_vctm b ON a.join_sn = b.join_sn"
    ).fetchone()[0]
    assert n == 0


def test_vctm_join_sn_zero_rejected(admin_conn, applied):
    with pytest.raises(errors.CheckViolation):
        _ins(admin_conn, "sdb1_i_pt_vctm", accd_sn=1, req_sn=1, vctm_sn=1, join_sn=0)
    with pytest.raises(errors.CheckViolation):
        _ins(
            admin_conn,
            "sdb1_i_pt_vctm",
            accd_sn=1,
            req_sn=1,
            vctm_sn=1,
            join_sn=0,
            join_sn_typ="1",
        )


@pytest.mark.parametrize(
    ("join_sn", "typ", "ok"),
    [(None, None, True), (5, "1", True), (5, None, False), (None, "1", False)],
)
def test_vctm_join_sn_and_typ_null_together(admin_conn, applied, join_sn, typ, ok):
    kw = {"accd_sn": 1, "req_sn": 1, "vctm_sn": 1, "join_sn": join_sn, "join_sn_typ": typ}
    if ok:
        _ins(admin_conn, "sdb1_i_pt_vctm", **kw)
        assert _count(admin_conn, "sdb1_i_pt_vctm") == 1
    else:
        with pytest.raises(errors.CheckViolation):
            _ins(admin_conn, "sdb1_i_pt_vctm", **kw)


def test_orphan_rows_allowed(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_pt_pmnt", accd_sn=999, req_sn=999, pol_sn=999, vctm_sn=999)
    _ins(admin_conn, "sdb1_i_pt_cont", accd_sn=999, req_sn=999, pol_sn=999)
    _ins(
        admin_conn,
        "sdb1_i_pt_pmntdtl",
        accd_sn=999,
        req_sn=999,
        pol_sn=999,
        vctm_sn=999,
        pmnt_amt=1,
    )
    _ins(
        admin_conn,
        "sdb1_i_pt_vctm",
        accd_sn=999,
        req_sn=999,
        vctm_sn=999,
        join_sn=5,
        join_sn_typ="1",
    )
    assert _count(admin_conn, "sdb1_i_pt_pmnt") == 1


# ---- 유효기간 테이블 ----

VALID = ("sdb1_i_ct_cont_valid", "sdb1_i_ct_mgg_valid")


@pytest.fixture
def parents(admin_conn, applied):
    _ins(admin_conn, "sdb1_i_ct_cont", row_id=1, pol_sn=1)
    _ins(admin_conn, "sdb1_i_ct_mgg", row_id=1, join_sn=1, pol_sn=1)


@pytest.mark.parametrize("table", VALID)
def test_valid_accepts_period_and_two_periods_for_one_row(admin_conn, parents, table):
    _ins(admin_conn, table, row_id=1, valid_start_ym="201806", valid_end_ym="201807")
    _ins(admin_conn, table, row_id=1, valid_start_ym="201809", valid_end_ym="202006")
    _ins(admin_conn, table, row_id=1, valid_start_ym="201808", valid_end_ym="201808")
    assert _count(admin_conn, table) == 3


@pytest.mark.parametrize("table", VALID)
def test_valid_rejects_missing_parent(admin_conn, parents, table):
    with pytest.raises(errors.ForeignKeyViolation):
        _ins(admin_conn, table, row_id=2, valid_start_ym="201806", valid_end_ym="201807")


@pytest.mark.parametrize("table", VALID)
def test_valid_pk_is_row_id_and_start(admin_conn, parents, table):
    _ins(admin_conn, table, row_id=1, valid_start_ym="201806", valid_end_ym="201807")
    with pytest.raises(errors.UniqueViolation):
        _ins(admin_conn, table, row_id=1, valid_start_ym="201806", valid_end_ym="201808")


@pytest.mark.parametrize("table", VALID)
@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("201807", "201806"),  # 시작 > 종료
        ("2018-6", "201806"),
        ("201806", "20180"),
        ("201813", "201813"),
        ("201800", "201806"),
        ("abcdef", "202006"),
        ("201805", "201806"),  # 원본 기간 밖 (앞)
        ("202006", "202007"),  # 원본 기간 밖 (뒤)
        ("999912", "999912"),
    ],
)
def test_valid_check_rejects(admin_conn, parents, table, start, end):
    with pytest.raises(errors.CheckViolation):
        _ins(admin_conn, table, row_id=1, valid_start_ym=start, valid_end_ym=end)


@pytest.mark.parametrize("table", VALID)
def test_valid_not_null(admin_conn, parents, table):
    for kw in (
        {"valid_start_ym": None, "valid_end_ym": "201806"},
        {"valid_start_ym": "201806", "valid_end_ym": None},
    ):
        with pytest.raises(errors.NotNullViolation):
            _ins(admin_conn, table, row_id=1, **kw)


@pytest.mark.parametrize("table", VALID)
def test_valid_bounds_are_accepted(admin_conn, parents, table):
    _ins(admin_conn, table, row_id=1, valid_start_ym="201806", valid_end_ym="202006")
    assert _count(admin_conn, table) == 1


def test_valid_range_matches_schema_months():
    ddl = read_ddl()
    assert f"'{YM_MONTHS[0]}'" in ddl and f"'{YM_MONTHS[-1]}'" in ddl


def test_parent_row_cannot_be_deleted_while_valid_rows_exist(admin_conn, parents):
    _ins(
        admin_conn, "sdb1_i_ct_cont_valid", row_id=1, valid_start_ym="201806", valid_end_ym="201807"
    )
    with pytest.raises(errors.ForeignKeyViolation):
        admin_conn.execute("DELETE FROM sdb1_i_ct_cont WHERE row_id = 1")


def test_comments_describe_new_meaning(admin_conn, applied):
    def col(table, column):
        return admin_conn.execute(
            "SELECT col_description((quote_ident(%s) || '.' || quote_ident(%s))::regclass, "
            "(SELECT attnum FROM pg_attribute WHERE attrelid = "
            "(quote_ident(%s) || '.' || quote_ident(%s))::regclass AND attname = %s))",
            (applied, table, applied, table, column),
        ).fetchone()[0]

    assert "해지월 기록이 없음" in col("sdb1_i_ct_cont", "ct_trmnt_dt")
    assert "해지하지 않았다는 뜻이 아님" in col("sdb1_i_ct_cont", "ct_trmnt_dt")
    assert "이력 없음" in col("sdb1_i_ct_cont", "ct_efctv_dt")
    assert "이력 없음" in col("sdb1_i_ct_cont", "ct_rst_dt")
    assert "999912" in col("sdb1_i_ct_cont", "ct_end_dt")
    assert "뜻을 확인하지 못" in col("sdb1_i_ct_cont", "ct_end_dt")
    assert "표본 밖" in col("sdb1_i_pt_vctm", "join_sn")
    for t in TABLES:
        c = col(t.name, "row_id")
        assert c is not None, t.name
        assert ("참조" if t.parent else "원본 파일의 행 순서") in c, t.name
    assert (
        "보험 가입 기간"
        in admin_conn.execute(
            "SELECT obj_description((quote_ident(%s) || '.sdb1_i_ct_cont_valid')::regclass)",
            (applied,),
        ).fetchone()[0]
    )


# ---- apply_ddl 동작 ----


def test_second_apply_fails_and_keeps_tables(admin_conn, applied):
    with pytest.raises(errors.DuplicateTable):
        apply_ddl(admin_conn)
    assert _tables(admin_conn, applied) == {t.name for t in TABLES}


def test_partial_failure_rolls_back_everything(admin_conn, schema):
    # 마지막 테이블이 이미 있으면 앞의 테이블도 남지 않아야 한다.
    admin_conn.execute("CREATE TABLE sdb1_i_pt_vctm (x int)")
    with pytest.raises(errors.DuplicateTable):
        apply_ddl(admin_conn)
    assert _tables(admin_conn, schema) == {"sdb1_i_pt_vctm"}
