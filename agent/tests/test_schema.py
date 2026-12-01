import dataclasses

import pytest

from nl2sql_core.data.schema import (
    SOURCE_TABLES,
    SOURCE_TABLES_BY_NAME,
    TABLES,
    TABLES_BY_NAME,
    VALID_TABLE_OF,
    YM_COLUMNS,
    YM_MONTHS,
    Column,
)

VALID_NAMES = ("sdb1_i_ct_cont_valid", "sdb1_i_ct_mgg_valid")


# ---- 원본 구조 (SOURCE_TABLES) ----


def test_eight_source_tables_with_unique_lowercase_names():
    assert len(SOURCE_TABLES) == 8
    names = [t.name for t in SOURCE_TABLES]
    assert len(set(names)) == 8
    assert all(n == n.lower() for n in names)


def test_ym_months_continuous_25():
    assert len(YM_MONTHS) == 25
    assert YM_MONTHS[0] == "201806"
    assert YM_MONTHS[-1] == "202006"
    assert len(set(YM_MONTHS)) == 25
    assert YM_COLUMNS[0] == "YM_201806"


def test_source_column_counts():
    assert len(SOURCE_TABLES_BY_NAME["sdb1_i_ct_cont"].columns) == 42
    assert len(SOURCE_TABLES_BY_NAME["sdb1_i_ct_mgg"].columns) == 35


def test_ym_columns_follow_original_columns():
    for name, head in (("sdb1_i_ct_cont", 17), ("sdb1_i_ct_mgg", 10)):
        cols = SOURCE_TABLES_BY_NAME[name].columns
        assert tuple(c.name for c in cols[head:]) == YM_COLUMNS
        assert all(c.kind == "ym_flag" and not c.nullable for c in cols[head:])


def test_original_names_uppercase_db_names_lowercase_no_row_id():
    for t in SOURCE_TABLES:
        assert "ROW_ID" not in t.column_names
        for c in t.columns:
            assert c.name == c.name.upper()
            assert c.db_name == c.name.lower()


def test_code_and_month_have_length():
    for t in TABLES:
        for c in t.columns:
            if c.kind in ("code", "month"):
                assert c.max_length and c.max_length > 0
            else:
                assert c.max_length is None
            if c.kind == "month":
                assert c.max_length == 6


def test_source_not_null_columns():
    ids = {"JOIN_SN", "POL_SN", "ACCD_SN", "REQ_SN", "VCTM_SN"}
    for t in SOURCE_TABLES:
        for c in t.columns:
            expected_not_null = c.name in ids or c.kind == "ym_flag" or c.name == "PMNT_AMT"
            assert (not c.nullable) == expected_not_null, (t.name, c.name)


def test_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        TABLES[0].name = "x"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        Column("A", "bigint").name = "B"  # type: ignore[misc]


def test_korean_names_and_source_csv_files():
    t = SOURCE_TABLES_BY_NAME["sdb1_i_ct_cont"]
    assert t.korean_name == "보험계약정보"
    assert t.csv_file == "SDB1_I_CT_CONT_PVT.csv"
    assert SOURCE_TABLES_BY_NAME["sdb1_i_pt_vctm"].csv_file == "SDB1_I_PT_VCTM.csv"


# ---- DB 구조 (TABLES) ----


def test_ten_tables_with_unique_names():
    assert len(TABLES) == 10
    assert len({t.name for t in TABLES}) == 10
    assert set(TABLES_BY_NAME) == {t.name for t in TABLES}
    assert {t.name for t in TABLES} == {t.name for t in SOURCE_TABLES} | set(VALID_NAMES)


def test_parent_comes_before_valid_table():
    order = [t.name for t in TABLES]
    for child, parent in (
        ("sdb1_i_ct_cont_valid", "sdb1_i_ct_cont"),
        ("sdb1_i_ct_mgg_valid", "sdb1_i_ct_mgg"),
    ):
        assert order.index(parent) < order.index(child)
        assert TABLES_BY_NAME[child].parent == parent
    assert VALID_TABLE_OF == {
        "sdb1_i_ct_cont": "sdb1_i_ct_cont_valid",
        "sdb1_i_ct_mgg": "sdb1_i_ct_mgg_valid",
    }
    assert [t.parent for t in TABLES if t.name not in VALID_NAMES] == [None] * 8


def test_csv_file_is_table_name_and_header_is_lowercase_db_names():
    for t in TABLES:
        assert t.csv_file == f"{t.name}.csv"
        assert all(n == n.lower() for n in t.db_column_names)
    assert TABLES_BY_NAME["sdb1_i_pt_vctm"].db_column_names == (
        "row_id",
        "accd_sn",
        "req_sn",
        "vctm_sn",
        "join_sn",
        "join_sn_typ",
        "is_indiv",
    )


def test_row_id_is_first_not_null_bigint_everywhere():
    for t in TABLES:
        first = t.columns[0]
        assert (first.db_name, first.kind, first.nullable) == ("row_id", "bigint", False)
        assert [c.db_name for c in t.columns].count("row_id") == 1


def test_db_tables_derive_from_source_without_ym():
    for src in SOURCE_TABLES:
        t = TABLES_BY_NAME[src.name]
        assert t.korean_name == src.korean_name
        kept = [c.db_name for c in src.columns if c.kind != "ym_flag"]
        assert list(t.db_column_names[1:]) == kept
        assert all(c.kind != "ym_flag" for c in t.columns)
    assert len(TABLES_BY_NAME["sdb1_i_ct_cont"].columns) == 18
    assert len(TABLES_BY_NAME["sdb1_i_ct_mgg"].columns) == 11


def test_valid_tables_columns():
    for name, korean in (
        ("sdb1_i_ct_cont_valid", "보험계약 유효기간"),
        ("sdb1_i_ct_mgg_valid", "보험담보 유효기간"),
    ):
        t = TABLES_BY_NAME[name]
        assert t.korean_name == korean
        assert t.db_column_names == ("row_id", "valid_start_ym", "valid_end_ym")
        assert all(not c.nullable for c in t.columns)
        assert [c.max_length for c in t.columns] == [None, 6, 6]


def test_vctm_join_sn_is_nullable_in_db_but_not_in_source():
    db = {c.db_name: c for c in TABLES_BY_NAME["sdb1_i_pt_vctm"].columns}
    src = {c.db_name: c for c in SOURCE_TABLES_BY_NAME["sdb1_i_pt_vctm"].columns}
    assert db["join_sn"].nullable and not src["join_sn"].nullable
    assert db["join_sn_typ"].nullable


def test_other_nullability_unchanged():
    for src in SOURCE_TABLES:
        db = {c.db_name: c for c in TABLES_BY_NAME[src.name].columns}
        for c in src.columns:
            if c.kind == "ym_flag" or (src.name, c.db_name) == ("sdb1_i_pt_vctm", "join_sn"):
                continue
            assert db[c.db_name].nullable == c.nullable
