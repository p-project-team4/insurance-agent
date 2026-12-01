"""전처리(nl2sql_core.data.preprocess) 테스트.

DB 없이 임시 폴더의 가짜 원본(사례 CSV 또는 손으로 만든 작은 CSV)만 쓴다.
`agent/data/` 는 열지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import traceback
from pathlib import Path

import pytest
from scenarios import write_scenario_csvs

from nl2sql_core.data import preprocess as pp
from nl2sql_core.data.preprocess import (
    PreprocessError,
    VerificationError,
    preprocess,
    read_manifest,
    verify_processed,
)
from nl2sql_core.data.schema import (
    SOURCE_TABLES,
    SOURCE_TABLES_BY_NAME,
    TABLES,
    YM_MONTHS,
)

RLPS = "sdb1_i_ct_rlps"
CONT = "sdb1_i_ct_cont"
MGG = "sdb1_i_ct_mgg"
ACCD = "sdb1_i_pt_accd"
PCONT = "sdb1_i_pt_cont"
PMNT = "sdb1_i_pt_pmnt"
PMNTDTL = "sdb1_i_pt_pmntdtl"
VCTM = "sdb1_i_pt_vctm"
CONT_V = "sdb1_i_ct_cont_valid"
MGG_V = "sdb1_i_ct_mgg_valid"
ALL_OUT_FILES = {t.csv_file for t in TABLES} | {"manifest.json"}


# ---------------------------------------------------------------- 도우미


def good_value(col) -> str:
    if col.kind == "bigint":
        return "5"
    if col.kind == "code":
        return "0" + "1" * (col.max_length - 1)
    if col.kind == "month":
        return "202001"
    return "0"  # ym_flag


def good_row(table: str, **over: str) -> list[str]:
    """필드 이름(대문자)으로 덮어쓸 수 있는 정상 원본 행. ym= 은 25자 0/1 문자열."""
    t = SOURCE_TABLES_BY_NAME[table]
    over = dict(over)
    ym = over.pop("ym", None)
    row = {c.name: good_value(c) for c in t.columns if c.kind != "ym_flag"}
    for k in over:
        assert k in row, k
    row.update(over)
    out = [row[c.name] for c in t.columns if c.kind != "ym_flag"]
    if any(c.kind == "ym_flag" for c in t.columns):
        out += list(ym if ym is not None else "0" * 25)
    return out


def write_raw(d: Path, rows: dict[str, list[list[str]]] | None = None, n: int = 3) -> Path:
    """원본 형식(CRLF) CSV 8개를 쓴다. rows 에 없는 테이블은 정상 행 n개."""
    d.mkdir(parents=True, exist_ok=True)
    rows = rows or {}
    for t in SOURCE_TABLES:
        body = rows.get(t.name)
        if body is None:
            body = [good_row(t.name) for _ in range(n)]
        lines = [",".join(t.column_names)] + [",".join(r) for r in body]
        (d / t.csv_file).write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return d


def read_out(out: Path, table: str) -> list[list[str]]:
    text = (out / f"{table}.csv").read_bytes().decode("ascii")
    assert text.endswith("\n") and "\r" not in text
    return [line.split(",") for line in text[:-1].split("\n")]


def snapshot(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(d.iterdir())}


def ym_from(spans: list[tuple[int, int]]) -> str:
    flags = ["0"] * 25
    for a, b in spans:
        for i in range(a, b + 1):
            flags[i] = "1"
    return "".join(flags)


def month(i: int) -> str:
    return YM_MONTHS[i]


@pytest.fixture
def raw(tmp_path) -> Path:
    return write_raw(tmp_path / "raw")


# ---------------------------------------------------------------- 변환 a~d, 바꾸지 않는 값


def test_outputs_exactly_eleven_files(raw, tmp_path):
    out = tmp_path / "out"
    preprocess(raw, out)
    assert {p.name for p in out.iterdir()} == ALL_OUT_FILES
    assert len(ALL_OUT_FILES) == 11


def test_header_is_lowercase_db_columns_and_lf_ascii_no_quotes(raw, tmp_path):
    out = tmp_path / "out"
    preprocess(raw, out)
    for t in TABLES:
        data = (out / t.csv_file).read_bytes()
        data.decode("ascii")
        assert b"\r" not in data and b'"' not in data and data.endswith(b"\n")
        assert data.split(b"\n")[0].decode() == ",".join(t.db_column_names)


def test_row_id_counts_from_one_in_original_order_per_table(tmp_path):
    rows = {PMNT: [good_row(PMNT, ACCD_SN=str(s)) for s in (30, 10, 20, 10)]}
    out = tmp_path / "out"
    preprocess(write_raw(tmp_path / "raw", rows), out)
    got = read_out(out, PMNT)
    assert [r[0] for r in got[1:]] == ["1", "2", "3", "4"]
    assert [r[1] for r in got[1:]] == ["30", "10", "20", "10"]
    assert [r[0] for r in read_out(out, RLPS)[1:]] == ["1", "2", "3"]


def test_vctm_outside_sample_becomes_null_pair(tmp_path):
    rows = {
        VCTM: [
            good_row(VCTM, VCTM_SN="1", JOIN_SN="0", JOIN_SN_TYP=" "),
            good_row(VCTM, VCTM_SN="2", JOIN_SN="0", JOIN_SN_TYP=""),
            good_row(VCTM, VCTM_SN="3", JOIN_SN="0", JOIN_SN_TYP="   "),
            good_row(VCTM, VCTM_SN="4", JOIN_SN="7", JOIN_SN_TYP="1"),
            good_row(VCTM, VCTM_SN="5", JOIN_SN="-7", JOIN_SN_TYP="2"),
        ]
    }
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", rows), out)
    got = read_out(out, VCTM)
    assert got[0] == [
        "row_id",
        "accd_sn",
        "req_sn",
        "vctm_sn",
        "join_sn",
        "join_sn_typ",
        "is_indiv",
    ]
    assert [(r[3], r[4], r[5]) for r in got[1:]] == [
        ("1", "", ""),
        ("2", "", ""),
        ("3", "", ""),
        ("4", "7", "1"),
        ("5", "-7", "2"),
    ]
    assert m.null_conversions["sdb1_i_pt_vctm.join_sn"] == 3
    assert m.null_conversions["sdb1_i_pt_vctm.join_sn_typ"] == 3


def test_cont_999912_to_null_only_in_efctv_rst_trmnt(tmp_path):
    rows = {
        CONT: [
            good_row(
                CONT,
                CT_EFCTV_DT="999912",
                CT_RST_DT="999912",
                CT_TRMNT_DT="999912",
                CT_END_DT="999912",
                CT_CNCLS_DT="999912",
                CT_ST_DT="999912",
            ),
            good_row(CONT, CT_EFCTV_DT="201907", CT_RST_DT="999912", CT_TRMNT_DT="201910"),
            good_row(CONT),
        ]
    }
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", rows), out)
    got = read_out(out, CONT)
    h = got[0]
    col = {n: i for i, n in enumerate(h)}
    r1, r2, r3 = got[1:]
    assert [r1[col[c]] for c in ("ct_efctv_dt", "ct_rst_dt", "ct_trmnt_dt")] == ["", "", ""]
    assert [r1[col[c]] for c in ("ct_end_dt", "ct_cncls_dt", "ct_st_dt")] == ["999912"] * 3
    assert [r2[col[c]] for c in ("ct_efctv_dt", "ct_rst_dt", "ct_trmnt_dt")] == [
        "201907",
        "",
        "201910",
    ]
    assert [r3[col[c]] for c in ("ct_efctv_dt", "ct_rst_dt", "ct_trmnt_dt")] == ["202001"] * 3
    assert m.null_conversions == {
        "sdb1_i_ct_cont.ct_efctv_dt": 1,
        "sdb1_i_ct_cont.ct_rst_dt": 2,
        "sdb1_i_ct_cont.ct_trmnt_dt": 1,
        "sdb1_i_pt_vctm.join_sn": 0,
        "sdb1_i_pt_vctm.join_sn_typ": 0,
    }


def test_other_999912_months_are_kept(tmp_path):
    rows = {
        PCONT: [good_row(PCONT, CT_END_DT="999912", CT_ST_DT="999912", CT_CNCLS_DT="999912")],
        PMNT: [good_row(PMNT, PMNT_DT="999912")],
        ACCD: [good_row(ACCD, ACCD_DT="999912", FST_RPT_DT="999912")],
    }
    out = tmp_path / "out"
    preprocess(write_raw(tmp_path / "raw", rows), out)
    pc = dict(zip(*read_out(out, PCONT), strict=True))
    assert (pc["ct_end_dt"], pc["ct_st_dt"], pc["ct_cncls_dt"]) == ("999912",) * 3
    assert dict(zip(*read_out(out, PMNT), strict=True))["pmnt_dt"] == "999912"
    ac = dict(zip(*read_out(out, ACCD), strict=True))
    assert (ac["accd_dt"], ac["fst_rpt_dt"]) == ("999912", "999912")


def test_values_are_not_touched(tmp_path):
    """앞자리 0, 음수, 0원, 완전 중복 행, 64비트 경계는 그대로 둔다."""
    big, small = "9223372036854775807", "-9223372036854775808"
    dup = good_row(PMNTDTL, PMNT_AMT="0", SCTR_CD="01", PMNT_RESN_CD="00A01")
    rows = {
        PMNTDTL: [
            dup,
            dup,
            good_row(PMNTDTL, PMNT_AMT="-300"),
            good_row(PMNTDTL, PMNT_AMT="400", PMNT_DTL_SN=big),
            good_row(PMNTDTL, PMNT_AMT=small),
        ],
        RLPS: [good_row(RLPS, SCTR_CD="01", CT_IN_RLTN_CD="02", GIS_CD="00")],
    }
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", rows), out)
    got = read_out(out, PMNTDTL)
    amt = got[0].index("pmnt_amt")
    assert [r[amt] for r in got[1:]] == ["0", "0", "-300", "400", small]
    assert got[1][1:] == got[2][1:] and got[1][0] != got[2][0]  # 완전 중복도 둘 다 남는다
    assert got[1][got[0].index("sctr_cd")] == "01"
    assert got[1][got[0].index("pmnt_resn_cd")] == "00A01"
    assert got[4][got[0].index("pmnt_dtl_sn")] == big
    assert m.amount_sums["sdb1_i_pt_pmntdtl.pmnt_amt"] == 0 + 0 - 300 + 400 + int(small)
    r = dict(zip(*read_out(out, RLPS), strict=True))
    assert (r["sctr_cd"], r["ct_in_rltn_cd"], r["gis_cd"]) == ("01", "02", "00")


# ---------------------------------------------------------------- 유효기간 (변환 c)

# (row 의 YM 패턴, 기대 (시작 인덱스, 종료 인덱스) 목록)
INTERVAL_CASES = {
    "all_ones": ([(0, 24)], [(0, 24)]),
    "all_zeros": ([], []),
    "first_only": ([(0, 0)], [(0, 0)]),
    "last_only": ([(24, 24)], [(24, 24)]),
    "several": ([(0, 1), (3, 5), (24, 24)], [(0, 1), (3, 5), (24, 24)]),
    "year_wrap_dec_to_jan": ([(5, 8)], [(5, 8)]),  # 201811 ~ 201902 한 구간
    "single_month_gaps": ([(2, 2), (4, 4), (6, 6)], [(2, 2), (4, 4), (6, 6)]),
}


def test_interval_cases_hand_computed(tmp_path):
    names = list(INTERVAL_CASES)
    rows = {
        CONT: [good_row(CONT, ym=ym_from(INTERVAL_CASES[n][0])) for n in names],
        MGG: [good_row(MGG, ym=ym_from(INTERVAL_CASES[n][0])) for n in reversed(names)],
    }
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", rows), out)
    for table, order in ((CONT_V, names), (MGG_V, list(reversed(names)))):
        got = read_out(out, table)
        assert got[0] == ["row_id", "valid_start_ym", "valid_end_ym"]
        expected = [
            [str(rid), month(a), month(b)]
            for rid, n in enumerate(order, start=1)
            for a, b in INTERVAL_CASES[n][1]
        ]
        assert got[1:] == expected
    # 12월 -> 1월
    assert ["6", "201811", "201902"] in read_out(out, CONT_V)
    assert m.output_files["sdb1_i_ct_cont_valid.csv"].rows == 1 + 0 + 1 + 1 + 3 + 1 + 3
    assert m.valid_periods["sdb1_i_ct_cont_valid"].first_ym == "201806"
    assert m.valid_periods["sdb1_i_ct_cont_valid"].last_ym == "202006"


def test_rows_without_any_one_stay_in_parent_with_zero_valid_rows(tmp_path):
    rows = {CONT: [good_row(CONT, ym="0" * 25), good_row(CONT, ym=ym_from([(3, 4)]))]}
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", rows), out)
    assert len(read_out(out, CONT)) == 3
    assert read_out(out, CONT_V)[1:] == [["2", "201809", "201810"]]
    assert m.rows_by_table()["sdb1_i_ct_cont"] == 2
    assert m.rows_by_table()["sdb1_i_ct_cont_valid"] == 1


def test_valid_rows_sorted_by_row_id_then_start(tmp_path):
    rows = {
        MGG: [good_row(MGG, ym=ym_from([(10, 11), (0, 1)])), good_row(MGG, ym=ym_from([(2, 2)]))]
    }
    out = tmp_path / "out"
    preprocess(write_raw(tmp_path / "raw", rows), out)
    assert read_out(out, MGG_V)[1:] == [
        ["1", "201806", "201807"],
        ["1", "201904", "201905"],
        ["2", "201808", "201808"],
    ]


def test_no_valid_rows_at_all_gives_null_span(tmp_path):
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", {CONT: [], MGG: []}), out)
    assert m.valid_periods["sdb1_i_ct_cont_valid"].first_ym is None
    assert m.valid_periods["sdb1_i_ct_mgg_valid"].last_ym is None
    assert read_out(out, CONT_V) == [["row_id", "valid_start_ym", "valid_end_ym"]]


def test_header_only_file_is_zero_rows_not_error(tmp_path):
    out = tmp_path / "out"
    m = preprocess(write_raw(tmp_path / "raw", {PMNT: []}), out)
    assert read_out(out, PMNT) == [list(TABLES_BY_NAME_LOCAL[PMNT].db_column_names)]
    assert m.rows_by_table()[PMNT] == 0
    assert m.source_files["SDB1_I_PT_PMNT.csv"].rows == 0


def test_last_line_without_terminator_is_accepted(tmp_path):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_PMNT.csv"
    p.write_bytes(p.read_bytes()[:-2])
    out = tmp_path / "out"
    assert preprocess(raw, out).rows_by_table()[PMNT] == 3


# ---------------------------------------------------------------- manifest


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("built")
    raw = base / "raw"
    counts = write_scenario_csvs(raw)
    out = base / "out"
    manifest = preprocess(raw, out)
    return raw, out, manifest, counts


def test_manifest_counts_match_scenarios_and_files(built):
    raw, out, m, counts = built
    assert m.format_version == 1
    assert m.rows_by_table()["sdb1_i_pt_pmnt"] == counts["sdb1_i_pt_pmnt"]
    for t in SOURCE_TABLES:
        assert m.source_files[t.csv_file].rows == counts[t.name]
        assert m.output_files[f"{t.name}.csv"].rows == counts[t.name]
        data = (raw / t.csv_file).read_bytes()
        assert m.source_files[t.csv_file].sha256 == hashlib.sha256(data).hexdigest()
    for t in TABLES:
        data = (out / t.csv_file).read_bytes()
        assert m.output_files[t.csv_file].sha256 == hashlib.sha256(data).hexdigest()
        assert m.output_files[t.csv_file].rows == data.count(b"\n") - 1
    assert set(m.output_files) == {t.csv_file for t in TABLES}
    assert set(m.source_files) == {t.csv_file for t in SOURCE_TABLES}


def test_manifest_amount_sums_equal_independent_sums(built):
    raw, _, m, _ = built
    import csv

    def total(file, col):
        with open(raw / file, newline="", encoding="ascii") as f:
            return sum(int(r[col]) for r in csv.DictReader(f))

    assert m.amount_sums == {
        "sdb1_i_ct_cont.ct_py_amt": total("SDB1_I_CT_CONT_PVT.csv", "CT_PY_AMT"),
        "sdb1_i_ct_mgg.mgg_amt_sum": total("SDB1_I_CT_MGG_PVT.csv", "MGG_AMT_SUM"),
        "sdb1_i_ct_mgg.mgg_amt_max": total("SDB1_I_CT_MGG_PVT.csv", "MGG_AMT_MAX"),
        "sdb1_i_ct_mgg.mgg_amt_min": total("SDB1_I_CT_MGG_PVT.csv", "MGG_AMT_MIN"),
        "sdb1_i_pt_pmntdtl.pmnt_amt": total("SDB1_I_PT_PMNTDTL.csv", "PMNT_AMT"),
    }
    assert m.amount_sums["sdb1_i_pt_pmntdtl.pmnt_amt"] > 0


def test_manifest_null_counts_equal_independent_counts(built):
    raw, _, m, _ = built
    import csv

    def rows(file):
        with open(raw / file, newline="", encoding="ascii") as f:
            return list(csv.DictReader(f))

    cont = rows("SDB1_I_CT_CONT_PVT.csv")
    vctm = rows("SDB1_I_PT_VCTM.csv")
    for c in ("ct_efctv_dt", "ct_rst_dt", "ct_trmnt_dt"):
        want = sum(r[c.upper()] == "999912" for r in cont)
        assert m.null_conversions[f"sdb1_i_ct_cont.{c}"] == want > 0
    zero = sum(r["JOIN_SN"] == "0" for r in vctm)
    assert m.null_conversions["sdb1_i_pt_vctm.join_sn"] == zero > 0
    assert m.null_conversions["sdb1_i_pt_vctm.join_sn_typ"] == zero


def test_manifest_valid_row_counts_and_span_equal_independent(built):
    raw, _, m, _ = built
    import csv

    for src, vt in (("SDB1_I_CT_CONT_PVT.csv", CONT_V), ("SDB1_I_CT_MGG_PVT.csv", MGG_V)):
        with open(raw / src, newline="", encoding="ascii") as f:
            flags = ["".join(r[f"YM_{mm}"] for mm in YM_MONTHS) for r in csv.DictReader(f)]
        n = sum(len(re.findall("1+", s)) for s in flags)
        assert m.output_files[f"{vt}.csv"].rows == n > 0
        firsts = [s.index("1") for s in flags if "1" in s]
        lasts = [s.rindex("1") for s in flags if "1" in s]
        assert m.valid_periods[vt].first_ym == month(min(firsts))
        assert m.valid_periods[vt].last_ym == month(max(lasts))


def test_manifest_json_is_deterministic_sorted_and_has_no_paths_or_time(built):
    raw, out, m, _ = built
    text = (out / "manifest.json").read_bytes().decode("ascii")
    obj = json.loads(text)
    assert text == json.dumps(obj, sort_keys=True, indent=2) + "\n"
    assert str(raw) not in text and str(out) not in text and "/" not in text
    assert not re.search(r"20[12]\d-\d\d-\d\d|T\d\d:\d\d", text)
    assert read_manifest(out) == m
    assert set(obj) == {
        "amount_sums",
        "format_version",
        "null_conversions",
        "output_files",
        "source_files",
        "valid_periods",
    }


def test_read_manifest_rejects_garbage(tmp_path):
    (tmp_path / "manifest.json").write_bytes(b"{not json LEAKVALUE")
    with pytest.raises(PreprocessError) as ei:
        read_manifest(tmp_path)
    assert "LEAKVALUE" not in str(ei.value)
    (tmp_path / "manifest.json").write_bytes(b'{"format_version": 1}')
    with pytest.raises(PreprocessError):
        read_manifest(tmp_path)
    with pytest.raises(PreprocessError):
        read_manifest(tmp_path / "nowhere")


def test_verify_passes_on_fresh_output(built):
    raw, out, _, _ = built
    assert verify_processed(raw, out) is None


# ---------------------------------------------------------------- 두 번 실행, 원본 보존


def test_two_runs_are_byte_identical(tmp_path):
    raw = write_scenario_dir(tmp_path / "raw")
    a, b = tmp_path / "a", tmp_path / "b"
    preprocess(raw, a)
    preprocess(raw, b)
    for name in ALL_OUT_FILES:
        assert (a / name).read_bytes() == (b / name).read_bytes()
    first = {n: (a / n).read_bytes() for n in ALL_OUT_FILES}
    preprocess(raw, a)  # 같은 폴더에 다시
    assert {n: (a / n).read_bytes() for n in ALL_OUT_FILES} == first


def write_scenario_dir(d: Path) -> Path:
    write_scenario_csvs(d)
    return d


def test_raw_is_untouched(tmp_path):
    raw = write_scenario_dir(tmp_path / "raw")
    before = snapshot(raw)
    preprocess(raw, tmp_path / "out")
    assert snapshot(raw) == before


def test_raw_is_untouched_even_on_failure(tmp_path):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_PMNT.csv"
    p.write_bytes(p.read_bytes().replace(b"202001", b"2020xx", 1))
    before = snapshot(raw)
    with pytest.raises(PreprocessError):
        preprocess(raw, tmp_path / "out")
    assert snapshot(raw) == before


def test_string_paths_are_accepted(tmp_path):
    raw = write_raw(tmp_path / "raw")
    preprocess(str(raw), str(tmp_path / "out"))
    verify_processed(str(raw), str(tmp_path / "out"))


# ---------------------------------------------------------------- 입력 오류


def _field_case(table, col, value, kind, marker=None, row=2):
    return (table, col, value, kind, marker if marker is not None else value.decode("ascii"), row)


FIELD_CASES = {
    "int_leading_zero": _field_case(RLPS, "JOIN_SN", b"0123", "canonical integer"),
    "int_plus_sign": _field_case(RLPS, "JOIN_SN", b"+4567", "canonical integer"),
    "int_minus_zero": _field_case(RLPS, "POL_SN", b"-0", "canonical integer", marker="-0"),
    "int_decimal": _field_case(RLPS, "JOIN_SN", b"12.5678", "canonical integer"),
    "int_garbage": _field_case(RLPS, "COM_SN", b"12LEAKX", "canonical integer"),
    "int_leading_space": _field_case(RLPS, "JOIN_SN", b" 7788", "surrounding whitespace"),
    "int_trailing_space": _field_case(RLPS, "JOIN_SN", b"7788 ", "surrounding whitespace"),
    "int_empty": _field_case(RLPS, "JOIN_SN", b"", "empty value", marker="zzzz"),
    "int_empty_nullable": _field_case(RLPS, "COM_SN", b"", "empty value", marker="zzzz"),
    "int_blank": _field_case(PMNTDTL, "PMNT_AMT", b"  ", "empty value", marker="zzzz"),
    "int_over_64bit": _field_case(PMNTDTL, "PMNT_AMT", b"9223372036854775808", "64-bit"),
    "int_under_64bit": _field_case(PMNTDTL, "PMNT_AMT", b"-9223372036854775809", "64-bit"),
    "int_huge": _field_case(RLPS, "JOIN_SN", b"9" * 40, "64-bit"),
    "code_too_long": _field_case(RLPS, "SCTR_CD", b"LEAKCODE", "code length"),
    "code_empty": _field_case(RLPS, "SCTR_CD", b"", "empty value", marker="zzzz"),
    "code_blank": _field_case(RLPS, "SCTR_CD", b" ", "empty value", marker="zzzz"),
    "code_leading_space": _field_case(RLPS, "SCTR_CD", b" Q", "surrounding whitespace", "Q"),
    "code_trailing_space": _field_case(RLPS, "SCTR_CD", b"Q ", "surrounding whitespace", "Q"),
    "code_empty_in_vctm_is_error_for_other_columns": _field_case(
        VCTM, "IS_INDIV", b"", "empty value", marker="zzzz"
    ),
    "vctm_typ_trailing_space": _field_case(VCTM, "JOIN_SN_TYP", b"7 ", "surrounding whitespace"),
    "month_short": _field_case(ACCD, "ACCD_DT", b"20201", "month format"),
    "month_13": _field_case(ACCD, "ACCD_DT", b"202013", "month format"),
    "month_00": _field_case(ACCD, "ACCD_DT", b"202000", "month format"),
    "month_dash": _field_case(ACCD, "FST_RPT_DT", b"2020-1", "month format"),
    "month_letters": _field_case(PMNT, "PMNT_DT", b"LEAKMO", "month format"),
    "month_long": _field_case(PMNT, "PMNT_DT", b"2020011", "month format"),
    "month_empty": _field_case(CONT, "CT_ST_DT", b"", "empty value", marker="zzzz"),
    "month_in_cont": _field_case(CONT, "CT_END_DT", b"21xx02", "month format"),
    "ym_two": _field_case(CONT, "YM_201806", b"22", "0 or 1"),
    "ym_empty": _field_case(MGG, "YM_202006", b"", "empty value", marker="zzzz"),
    "ym_letter": _field_case(MGG, "YM_201912", b"LEAKY", "0 or 1"),
    "non_ascii": _field_case(RLPS, "CT_IN_RLTN_CD", b"L\xc3\xa9", "non-ASCII", marker="\u00e9"),
    "non_ascii_latin1": _field_case(RLPS, "GIS_CD", b"\xe9\xff", "non-ASCII", marker="\\xe9"),
    "quote": _field_case(RLPS, "CT_RLPS_GBN_CD", b'"', "quote", marker='"'),
    "quote_in_value": _field_case(PMNTDTL, "PMNT_AMT", b'12"3456', "quote"),
    "nul": _field_case(RLPS, "SCTR_CD", b"L\x00", "NUL", marker="\x00"),
    "tab": _field_case(RLPS, "SCTR_CD", b"L\t", "control character", marker="\t"),
    "vctm_zero_with_typ": _field_case(VCTM, "JOIN_SN_TYP", b"Q", "JOIN_SN and JOIN_SN_TYP"),
    "typ_mismatch_first_row": _field_case(
        VCTM, "JOIN_SN_TYP", b"Q", "JOIN_SN and JOIN_SN_TYP", row=1
    ),
}


def _mutate_field(raw: Path, table, col, value, row):
    t = SOURCE_TABLES_BY_NAME[table]
    p = raw / t.csv_file
    lines = p.read_bytes().split(b"\r\n")
    f = lines[row].split(b",")
    f[t.column_names.index(col)] = value
    lines[row] = b",".join(f)
    p.write_bytes(b"\r\n".join(lines))
    return t.csv_file


def _rows_for_case(table, col):
    """VCTM 사례는 JOIN_SN=0 + 공백 TYP 행을 바탕으로 만든다."""
    if table != VCTM:
        return None
    base = good_row(VCTM, JOIN_SN="0", JOIN_SN_TYP=" ")
    if col == "JOIN_SN_TYP":
        return {VCTM: [base, base, base]}
    return None


def chain(exc: BaseException):
    seen, stack = [], [exc]
    while stack:
        e = stack.pop()
        if e is None or any(e is s for s in seen):
            continue
        seen.append(e)
        stack += [e.__cause__, e.__context__]
    return seen


def assert_no_leak(exc: BaseException, marker: str, allowed: tuple[str, ...] = ()):
    texts = []
    for e in chain(exc):
        texts += [str(e), repr(e), repr(e.args)]
    for e in chain(exc):
        texts.append("".join(traceback.format_exception_only(e)))
    for t in texts:
        for a in allowed:
            t = t.replace(a, "")
        assert marker not in t, f"값이 오류에 새어 나왔다: {t!r}"


def run_cli(raw: Path, out: Path, cwd: Path):
    return subprocess.run(
        [sys.executable, "-m", "nl2sql_core.data.preprocess", "--raw", str(raw), "--out", str(out)],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=120,
    )


def assert_failed_cleanly(tmp_path: Path, out: Path):
    assert not out.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["raw"]


@pytest.mark.parametrize("case", list(FIELD_CASES))
def test_field_errors_stop_everything_without_leaking_values(tmp_path, case):
    table, col, value, kind, marker, row = FIELD_CASES[case]
    raw = write_raw(tmp_path / "raw", _rows_for_case(table, col))
    file = _mutate_field(raw, table, col, value, row)
    out = tmp_path / "out"
    with pytest.raises(PreprocessError) as ei:
        preprocess(raw, out)
    msg = str(ei.value)
    assert file in msg and f"row {row}" in msg and re.search(kind, msg), msg
    if kind not in ("JOIN_SN and JOIN_SN_TYP",) and "column count" not in msg:
        assert col in msg
    assert_no_leak(ei.value, marker, allowed=(file, col, f"row {row}"))
    assert_failed_cleanly(tmp_path, out)
    cli = run_cli(raw, out, tmp_path)
    assert cli.returncode == 2, cli.stderr
    for stream in (cli.stdout, cli.stderr):
        s = stream
        for a in (file, col, f"row {row}"):
            s = s.replace(a, "")
        assert marker not in s
    assert "Traceback" not in cli.stderr and "Traceback" not in cli.stdout
    assert file in cli.stderr
    assert_failed_cleanly(tmp_path, out)


def test_vctm_join_sn_nonzero_with_blank_typ_is_error_without_leak(tmp_path):
    rows = {VCTM: [good_row(VCTM, JOIN_SN="7770777", JOIN_SN_TYP=" ")]}
    raw = write_raw(tmp_path / "raw", rows)
    with pytest.raises(PreprocessError) as ei:
        preprocess(raw, tmp_path / "out")
    assert "JOIN_SN" in str(ei.value) and "row 1" in str(ei.value)
    assert_no_leak(ei.value, "7770777")
    cli = run_cli(raw, tmp_path / "out", tmp_path)
    assert cli.returncode == 2 and "7770777" not in cli.stdout + cli.stderr


@pytest.mark.parametrize("t", SOURCE_TABLES, ids=lambda t: t.name)
def test_missing_file(tmp_path, t):
    raw = write_raw(tmp_path / "raw")
    (raw / t.csv_file).unlink()
    with pytest.raises(PreprocessError, match="not found") as ei:
        preprocess(raw, tmp_path / "out")
    assert t.csv_file in str(ei.value)
    assert_failed_cleanly(tmp_path, tmp_path / "out")


def test_raw_dir_missing(tmp_path):
    with pytest.raises(PreprocessError, match="raw"):
        preprocess(tmp_path / "nope", tmp_path / "out")


def test_symlinked_input_is_rejected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    real = tmp_path / "real.csv"
    p = raw / "SDB1_I_PT_PMNT.csv"
    p.rename(real)
    p.symlink_to(real)
    with pytest.raises(PreprocessError, match="symbolic link"):
        preprocess(raw, tmp_path / "out")
    assert_no_out(tmp_path)


def assert_no_out(tmp_path):
    assert not (tmp_path / "out").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]


def test_directory_instead_of_file_is_rejected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    (raw / "SDB1_I_PT_PMNT.csv").unlink()
    (raw / "SDB1_I_PT_PMNT.csv").mkdir()
    with pytest.raises(PreprocessError, match="not a regular file"):
        preprocess(raw, tmp_path / "out")


def test_header_wrong_order(tmp_path):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_CT_RLPS.csv"
    lines = p.read_bytes().split(b"\r\n")
    h = lines[0].split(b",")
    h[1], h[2] = h[2], h[1]
    lines[0] = b",".join(h)
    p.write_bytes(b"\r\n".join(lines))
    with pytest.raises(PreprocessError, match="header") as ei:
        preprocess(raw, tmp_path / "out")
    assert "SDB1_I_CT_RLPS.csv" in str(ei.value) and "column 2" in str(ei.value)
    assert "JOIN_SN_TYP" in str(ei.value)  # 기대한 컬럼명은 알려준다
    assert_no_out(tmp_path)


@pytest.mark.parametrize(
    "edit",
    [
        lambda h: h + [b"EXTRA"],
        lambda h: h[:-1],
        lambda h: [x.lower() for x in h],
        lambda h: [b"\xef\xbb\xbf" + h[0]] + h[1:],
        lambda h: [b""] + h[1:],
    ],
    ids=["extra", "fewer", "lowercase", "bom", "empty_name"],
)
def test_header_other_errors(tmp_path, edit):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_ACCD.csv"
    lines = p.read_bytes().split(b"\r\n")
    lines[0] = b",".join(edit(lines[0].split(b",")))
    p.write_bytes(b"\r\n".join(lines))
    with pytest.raises(PreprocessError, match="header"):
        preprocess(raw, tmp_path / "out")
    assert_no_out(tmp_path)


def test_ym_header_order_is_checked(tmp_path):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_CT_MGG_PVT.csv"
    lines = p.read_bytes().split(b"\r\n")
    h = lines[0].split(b",")
    h[-1], h[-2] = h[-2], h[-1]
    lines[0] = b",".join(h)
    p.write_bytes(b"\r\n".join(lines))
    with pytest.raises(PreprocessError, match="header"):
        preprocess(raw, tmp_path / "out")


def test_empty_file_has_no_header(tmp_path):
    raw = write_raw(tmp_path / "raw")
    (raw / "SDB1_I_PT_VCTM.csv").write_bytes(b"")
    with pytest.raises(PreprocessError, match="header"):
        preprocess(raw, tmp_path / "out")


def test_file_without_header_does_not_leak_first_data_row(tmp_path):
    raw = write_raw(tmp_path / "raw")
    t = SOURCE_TABLES_BY_NAME[RLPS]
    row = good_row(RLPS, SCTR_CD="LK", GIS_CD="ZW", JOIN_SN="987654321")
    (raw / t.csv_file).write_bytes((",".join(row) + "\r\n").encode())
    out = tmp_path / "out"
    with pytest.raises(PreprocessError, match="header") as ei:
        preprocess(raw, out)
    for marker in ("987654321", "LK", "ZW"):
        assert_no_leak(ei.value, marker, allowed=("SDB1_I_CT_RLPS.csv",))
    cli = run_cli(raw, out, tmp_path)
    assert cli.returncode == 2
    assert "987654321" not in cli.stdout + cli.stderr
    assert_failed_cleanly(tmp_path, out)


def test_header_error_does_not_print_found_header_names(tmp_path):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_PMNT.csv"
    lines = p.read_bytes().split(b"\r\n")
    lines[0] = lines[0].replace(b"PMNT_DT", b"SECRETNAME")
    p.write_bytes(b"\r\n".join(lines))
    with pytest.raises(PreprocessError) as ei:
        preprocess(raw, tmp_path / "out")
    assert_no_leak(ei.value, "SECRETNAME")


def test_lf_only_line_ending_is_error(tmp_path):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_PMNT.csv"
    p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    with pytest.raises(PreprocessError, match="CRLF"):
        preprocess(raw, tmp_path / "out")


@pytest.mark.parametrize("where", ["middle", "end", "first_data"])
def test_blank_line_is_error_not_skipped(tmp_path, where):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_PMNT.csv"
    lines = p.read_bytes().split(b"\r\n")  # header, 3 rows, ''
    if where == "middle":
        lines.insert(2, b"")
        row = 2
    elif where == "first_data":
        lines.insert(1, b"")
        row = 1
    else:
        lines.insert(len(lines) - 1, b"")
        row = 4
    p.write_bytes(b"\r\n".join(lines))
    with pytest.raises(PreprocessError, match="blank line") as ei:
        preprocess(raw, tmp_path / "out")
    assert f"row {row}" in str(ei.value)


@pytest.mark.parametrize("extra", [b"LEAKEXTRA", None])
def test_wrong_column_count(tmp_path, extra):
    raw = write_raw(tmp_path / "raw")
    p = raw / "SDB1_I_PT_PMNT.csv"
    lines = p.read_bytes().split(b"\r\n")
    f = lines[2].split(b",")
    lines[2] = b",".join(f + [extra] if extra else f[:-1])
    p.write_bytes(b"\r\n".join(lines))
    with pytest.raises(PreprocessError, match="column count") as ei:
        preprocess(raw, tmp_path / "out")
    assert "row 2" in str(ei.value)
    assert_no_leak(ei.value, "LEAKEXTRA")


def test_failure_later_in_big_file_still_cleans_up(tmp_path):
    rows = {PMNT: [good_row(PMNT) for _ in range(500)] + [good_row(PMNT, PMNT_DT="bad!")]}
    raw = write_raw(tmp_path / "raw", rows)
    with pytest.raises(PreprocessError, match="row 501"):
        preprocess(raw, tmp_path / "out")
    assert_no_out(tmp_path)


# ---------------------------------------------------------------- 안전한 교체


def make_previous(tmp_path, raw=None) -> tuple[Path, Path, dict[str, bytes]]:
    raw = raw or write_raw(tmp_path / "raw")
    out = tmp_path / "out"
    preprocess(raw, out)
    return raw, out, {p.name: p.read_bytes() for p in out.iterdir()}


def out_bytes(out: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in out.iterdir()}


def test_replaces_previous_result_when_everything_passes(tmp_path):
    raw, out, before = make_previous(tmp_path)
    write_raw(raw, {PMNT: [good_row(PMNT, ACCD_SN="99")]})  # 원본이 바뀜
    preprocess(raw, out)
    after = out_bytes(out)
    assert after["sdb1_i_pt_pmnt.csv"] != before["sdb1_i_pt_pmnt.csv"]
    assert read_out(out, PMNT)[1][1] == "99"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", "raw"]


def test_verification_failure_keeps_previous_result_and_removes_temp(tmp_path, monkeypatch):
    raw, out, before = make_previous(tmp_path)
    write_raw(raw, {PMNT: [good_row(PMNT, ACCD_SN="99")]})

    def boom(raw_dir, processed_dir):
        raise VerificationError("boom")

    monkeypatch.setattr(pp, "verify_processed", boom)
    with pytest.raises(VerificationError):
        preprocess(raw, out)
    assert out_bytes(out) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", "raw"]


def test_verification_of_temp_result_really_runs_before_swap(tmp_path, monkeypatch):
    raw = write_raw(tmp_path / "raw")
    seen = {}

    def spy(raw_dir, processed_dir):
        seen["dir"] = Path(processed_dir)
        seen["files"] = {p.name for p in Path(processed_dir).iterdir()}
        seen["out_exists"] = (tmp_path / "out").exists()

    monkeypatch.setattr(pp, "verify_processed", spy)
    preprocess(raw, tmp_path / "out")
    assert seen["files"] == ALL_OUT_FILES
    assert seen["out_exists"] is False and seen["dir"] != tmp_path / "out"
    assert seen["dir"].parent == tmp_path


def test_swap_failure_restores_previous_result(tmp_path, monkeypatch):
    raw, out, before = make_previous(tmp_path)
    write_raw(raw, {PMNT: [good_row(PMNT, ACCD_SN="99")]})
    calls = []
    real = pp._rename

    def flaky(src, dst):
        calls.append((src, dst))
        if len(calls) == 2:
            raise OSError("simulated failure")
        real(src, dst)

    monkeypatch.setattr(pp, "_rename", flaky)
    with pytest.raises(OSError, match="simulated"):
        preprocess(raw, out)
    assert len(calls) == 3  # 이전 폴더 치우기, 새 폴더 넣기(실패), 되돌리기
    assert out_bytes(out) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", "raw"]


def test_swap_failure_without_previous_leaves_nothing(tmp_path, monkeypatch):
    raw = write_raw(tmp_path / "raw")

    def fail(src, dst):
        raise OSError("simulated failure")

    monkeypatch.setattr(pp, "_rename", fail)
    with pytest.raises(OSError):
        preprocess(raw, tmp_path / "out")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["raw"]


def test_keyboard_interrupt_during_write_cleans_temp(tmp_path, monkeypatch):
    raw = write_raw(tmp_path / "raw")

    def interrupt(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(pp, "verify_processed", interrupt)
    with pytest.raises(KeyboardInterrupt):
        preprocess(raw, tmp_path / "out")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["raw"]


def test_empty_existing_out_dir_is_used(tmp_path):
    raw = write_raw(tmp_path / "raw")
    (tmp_path / "out").mkdir()
    preprocess(raw, tmp_path / "out")
    assert {p.name for p in (tmp_path / "out").iterdir()} == ALL_OUT_FILES


@pytest.mark.parametrize(
    "setup",
    ["unknown_file", "subdir", "hidden_file", "no_manifest", "bad_manifest", "csv_is_dir"],
)
def test_foreign_or_unrecognized_out_dir_is_protected(tmp_path, setup):
    raw, out, _ = make_previous(tmp_path)
    if setup == "unknown_file":
        (out / "notes.txt").write_text("keep me")
    elif setup == "subdir":
        (out / "sub").mkdir()
        (out / "sub" / "x").write_text("keep me")
    elif setup == "hidden_file":
        (out / ".DS_Store").write_text("x")
    elif setup == "no_manifest":
        (out / "manifest.json").unlink()
    elif setup == "bad_manifest":
        (out / "manifest.json").write_text("{}")
    elif setup == "csv_is_dir":
        (out / "sdb1_i_pt_pmnt.csv").unlink()
        (out / "sdb1_i_pt_pmnt.csv").mkdir()
    before = sorted(str(p.relative_to(out)) for p in out.rglob("*"))
    contents = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    with pytest.raises(PreprocessError):
        preprocess(raw, out)
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*")) == before
    assert {p: p.read_bytes() for p in out.rglob("*") if p.is_file()} == contents
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", "raw"]


def test_foreign_dir_with_only_a_user_file_is_protected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    out = tmp_path / "out"
    out.mkdir()
    (out / "mine.txt").write_text("keep me")
    with pytest.raises(PreprocessError):
        preprocess(raw, out)
    assert (out / "mine.txt").read_text() == "keep me"


def test_out_is_a_file_is_rejected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    (tmp_path / "out").write_text("file")
    with pytest.raises(PreprocessError):
        preprocess(raw, tmp_path / "out")
    assert (tmp_path / "out").read_text() == "file"


# ---------------------------------------------------------------- 경로 검사


def test_out_equal_raw_is_rejected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    before = snapshot(raw)
    with pytest.raises(PreprocessError, match="overlap"):
        preprocess(raw, raw)
    assert snapshot(raw) == before


def test_out_inside_raw_is_rejected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    with pytest.raises(PreprocessError, match="overlap"):
        preprocess(raw, raw / "processed")
    assert not (raw / "processed").exists()


def test_raw_inside_out_is_rejected(tmp_path):
    out = tmp_path / "out"
    raw = write_raw(out / "raw")
    with pytest.raises(PreprocessError, match="overlap"):
        preprocess(raw, out)
    assert {p.name for p in out.iterdir()} == {"raw"}


def test_overlap_is_checked_after_resolving_paths(tmp_path):
    raw = write_raw(tmp_path / "raw")
    alias = tmp_path / "alias"
    alias.symlink_to(raw)
    with pytest.raises(PreprocessError, match="overlap"):
        preprocess(raw, alias / "sub")
    with pytest.raises(PreprocessError, match="overlap"):
        preprocess(raw, tmp_path / "x" / ".." / "raw")


def test_symlinked_out_dir_is_rejected(tmp_path):
    raw = write_raw(tmp_path / "raw")
    real = tmp_path / "real_out"
    real.mkdir()
    (tmp_path / "out").symlink_to(real)
    with pytest.raises(PreprocessError, match="symbolic link"):
        preprocess(raw, tmp_path / "out")
    assert list(real.iterdir()) == []


# ---------------------------------------------------------------- 권한


@pytest.mark.parametrize("umask", [0o022, 0o000])
def test_permissions_dir_0700_files_0600(tmp_path, umask):
    raw = write_raw(tmp_path / "raw")
    old = os.umask(umask)
    try:
        preprocess(raw, tmp_path / "out")
        preprocess(raw, tmp_path / "out")  # 교체 후에도
    finally:
        os.umask(old)
    out = tmp_path / "out"
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for p in out.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, p.name


# ---------------------------------------------------------------- verify_processed 변조


def refresh(out: Path) -> None:
    """결과 파일을 바꾼 뒤 manifest 의 결과 해시·행 수만 새 파일에 맞게 다시 계산한다."""
    p = out / "manifest.json"
    m = json.loads(p.read_bytes())
    for name, info in m["output_files"].items():
        data = (out / name).read_bytes()
        info["sha256"] = hashlib.sha256(data).hexdigest()
        info["rows"] = max(data.count(b"\n") - 1, 0)
    p.write_bytes((json.dumps(m, sort_keys=True, indent=2) + "\n").encode())


def edit_lines(out: Path, table: str, fn, *, fix=True):
    p = out / f"{table}.csv"
    lines = p.read_bytes().decode("ascii").split("\n")
    assert lines[-1] == ""
    body = fn(lines[:-1])
    p.write_bytes(("\n".join(body) + "\n").encode("ascii"))
    if fix:
        refresh(out)


def edit_manifest(out: Path, fn):
    p = out / "manifest.json"
    m = json.loads(p.read_bytes())
    fn(m)
    p.write_bytes((json.dumps(m, sort_keys=True, indent=2) + "\n").encode())


@pytest.fixture
def copy(built, tmp_path):
    raw, out, _, _ = built
    dst = tmp_path / "proc"
    shutil.copytree(out, dst)
    for p in dst.iterdir():
        p.chmod(0o600)
    return raw, dst


def set_field(line: str, idx: int, value: str) -> str:
    f = line.split(",")
    f[idx] = value
    return ",".join(f)


def col_idx(table: str, name: str) -> int:
    return TABLES_BY_NAME_LOCAL[table].db_column_names.index(name)


TABLES_BY_NAME_LOCAL = {t.name: t for t in TABLES}


def find_line(out: Path, table: str, pred) -> int:
    lines = (out / f"{table}.csv").read_text().split("\n")
    for i, line in enumerate(lines[1:-1], start=1):
        if pred(line.split(",")):
            return i
    raise AssertionError("대상 행이 없다")


def test_verify_baseline_ok(copy):
    raw, out = copy
    verify_processed(raw, out)


def test_tamper_one_value(copy):
    raw, out = copy
    i = col_idx(PMNTDTL, "pmnt_amt")
    edit_lines(
        out, PMNTDTL, lambda L: [L[0], set_field(L[1], i, str(int(L[1].split(",")[i]) + 1)), *L[2:]]
    )
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_one_character_in_a_code(copy):
    raw, out = copy
    i = col_idx(RLPS, "gis_cd")
    edit_lines(out, RLPS, lambda L: [*L[:3], set_field(L[3], i, "ZZ"), *L[4:]])
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_leading_zero_dropped(copy):
    raw, out = copy
    i = col_idx(RLPS, "sctr_cd")
    n = find_line(out, RLPS, lambda f: f[i].startswith("0"))
    edit_lines(
        out, RLPS, lambda L: [*L[:n], set_field(L[n], i, L[n].split(",")[i][1:]), *L[n + 1 :]]
    )
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_delete_middle_row(copy):
    raw, out = copy
    edit_lines(out, PMNT, lambda L: [*L[:3], *L[4:]])
    with pytest.raises(VerificationError, match="row_id"):
        verify_processed(raw, out)


def test_tamper_delete_last_row(copy):
    raw, out = copy
    edit_lines(out, PMNT, lambda L: L[:-1])
    with pytest.raises(VerificationError, match="missing rows"):
        verify_processed(raw, out)


def test_tamper_append_row(copy):
    raw, out = copy
    n = len((out / "sdb1_i_pt_pmnt.csv").read_text().split("\n")) - 2
    edit_lines(out, PMNT, lambda L: [*L, set_field(L[-1], 0, str(n + 1))])
    with pytest.raises(VerificationError, match="extra rows"):
        verify_processed(raw, out)


def test_tamper_swap_rows_keeping_row_ids(copy):
    raw, out = copy

    def swap(L):
        a, b = L[2].split(","), L[3].split(",")
        a2, b2 = [a[0], *b[1:]], [b[0], *a[1:]]
        return [L[0], L[1], ",".join(a2), ",".join(b2), *L[4:]]

    edit_lines(out, PMNTDTL, swap)
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_swap_whole_rows(copy):
    raw, out = copy
    edit_lines(out, PMNTDTL, lambda L: [L[0], L[2], L[1], *L[3:]])
    with pytest.raises(VerificationError, match="row_id"):
        verify_processed(raw, out)


def test_tamper_row_id_changed(copy):
    raw, out = copy
    edit_lines(out, ACCD, lambda L: [L[0], set_field(L[1], 0, "99"), *L[2:]])
    with pytest.raises(VerificationError, match="row_id"):
        verify_processed(raw, out)


def test_tamper_row_id_zero_based(copy):
    raw, out = copy
    edit_lines(
        out,
        ACCD,
        lambda L: [L[0]] + [set_field(x, 0, str(int(x.split(",")[0]) - 1)) for x in L[1:]],
    )
    with pytest.raises(VerificationError, match="row_id"):
        verify_processed(raw, out)


def test_tamper_disallowed_null_in_code(copy):
    raw, out = copy
    i = col_idx(PMNT, "ins_gbn_cd")
    edit_lines(out, PMNT, lambda L: [L[0], set_field(L[1], i, ""), *L[2:]])
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_disallowed_null_in_end_dt(copy):
    raw, out = copy
    i = col_idx(CONT, "ct_end_dt")
    n = find_line(out, CONT, lambda f: f[i] == "999912")
    edit_lines(out, CONT, lambda L: [*L[:n], set_field(L[n], i, ""), *L[n + 1 :]])
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_null_conversion_undone_in_cont(copy):
    raw, out = copy
    i = col_idx(CONT, "ct_efctv_dt")
    n = find_line(out, CONT, lambda f: f[i] == "")
    edit_lines(out, CONT, lambda L: [*L[:n], set_field(L[n], i, "999912"), *L[n + 1 :]])
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_vctm_null_undone(copy):
    raw, out = copy
    i, j = col_idx(VCTM, "join_sn"), col_idx(VCTM, "join_sn_typ")
    n = find_line(out, VCTM, lambda f: f[i] == "")
    edit_lines(
        out, VCTM, lambda L: [*L[:n], set_field(set_field(L[n], i, "0"), j, " "), *L[n + 1 :]]
    )
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def test_tamper_vctm_only_one_of_pair_nulled(copy):
    raw, out = copy
    i = col_idx(VCTM, "join_sn")
    j = col_idx(VCTM, "join_sn_typ")
    n = find_line(out, VCTM, lambda f: f[i] != "")
    edit_lines(out, VCTM, lambda L: [*L[:n], set_field(L[n], j, ""), *L[n + 1 :]])
    with pytest.raises(VerificationError, match="value mismatch"):
        verify_processed(raw, out)


def valid_rows(out: Path, table=CONT_V):
    return [r.split(",") for r in (out / f"{table}.csv").read_text().split("\n")[1:-1]]


def month_plus(m: str, k: int) -> str:
    return month(YM_MONTHS.index(m) + k)


@pytest.mark.parametrize("table", [CONT_V, MGG_V])
def test_tamper_valid_end_shortened(copy, table):
    raw, out = copy
    rid, a, b = valid_rows(out, table)[0]
    assert b != a
    edit_lines(out, table, lambda L: [L[0], f"{rid},{a},{month_plus(b, -1)}", *L[2:]])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_end_extended(copy):
    raw, out = copy
    rows = valid_rows(out)
    i = next(
        k
        for k, r in enumerate(rows)
        if r[2] != "202006" and (k + 1 == len(rows) or rows[k + 1][0] != r[0])
    )
    rid, a, b = rows[i]
    edit_lines(out, CONT_V, lambda L: [*L[: i + 1], f"{rid},{a},{month_plus(b, 1)}", *L[i + 2 :]])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_interval_split_with_gap(copy):
    raw, out = copy
    rid, a, b = next(r for r in valid_rows(out) if r[1] == "201806" and r[2] == "202006")
    n = 1 + valid_rows(out).index([rid, a, b])
    edit_lines(
        out,
        CONT_V,
        lambda L: [*L[:n], f"{rid},201806,201808", f"{rid},201810,202006", *L[n + 1 :]],
    )
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_interval_split_adjacent_not_maximal(copy):
    raw, out = copy
    rid, a, b = next(r for r in valid_rows(out) if r[1] == "201806" and r[2] == "202006")
    n = 1 + valid_rows(out).index([rid, a, b])
    edit_lines(
        out,
        CONT_V,
        lambda L: [*L[:n], f"{rid},201806,201808", f"{rid},201809,202006", *L[n + 1 :]],
    )
    with pytest.raises(VerificationError, match="not maximal"):
        verify_processed(raw, out)


def test_tamper_valid_overlapping_intervals(copy):
    raw, out = copy
    rid, a, b = next(r for r in valid_rows(out) if r[1] == "201806" and r[2] == "202006")
    n = 1 + valid_rows(out).index([rid, a, b])
    edit_lines(
        out,
        CONT_V,
        lambda L: [*L[:n], f"{rid},201806,201812", f"{rid},201810,202006", *L[n + 1 :]],
    )
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


@pytest.mark.parametrize("table", [CONT_V, MGG_V])
def test_tamper_valid_row_missing(copy, table):
    raw, out = copy
    edit_lines(out, table, lambda L: [L[0], *L[2:]])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_last_row_missing(copy):
    raw, out = copy
    edit_lines(out, CONT_V, lambda L: L[:-1])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_row_added_for_row_without_ones(copy):
    raw, out = copy
    import csv

    with open(raw / "SDB1_I_CT_CONT_PVT.csv", newline="", encoding="ascii") as f:
        flags = ["".join(r[f"YM_{m}"] for m in YM_MONTHS) for r in csv.DictReader(f)]
    # 사례 데이터에는 1이 없는 행이 없으므로, 부모 행의 구간에 없는 달을 가진 행을 찾는다
    rid = next(i for i, s in enumerate(flags, start=1) if "0" in s)
    s = flags[rid - 1]
    k = s.index("0")
    existing = [r for r in valid_rows(out) if int(r[0]) == rid]
    assert existing
    extra = f"{rid},{month(k)},{month(k)}"
    edit_lines(out, CONT_V, lambda L: [*L, extra])
    with pytest.raises(VerificationError):
        verify_processed(raw, out)


def test_tamper_valid_orphan_row(copy):
    raw, out = copy
    edit_lines(out, CONT_V, lambda L: [*L, "999999,201806,201806"])
    with pytest.raises(VerificationError, match="no parent"):
        verify_processed(raw, out)


def test_tamper_valid_orphan_row_in_the_middle(copy):
    raw, out = copy
    n_parent = len((out / "sdb1_i_ct_cont.csv").read_text().split("\n")) - 2
    edit_lines(out, MGG_V, lambda L: [L[0], f"{n_parent + 5},201806,201806", *L[1:]])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_out_of_range_month(copy):
    raw, out = copy
    rid, a, b = valid_rows(out)[0]
    edit_lines(out, CONT_V, lambda L: [L[0], f"{rid},{a},202007", *L[2:]])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


def test_tamper_valid_rows_out_of_order(copy):
    raw, out = copy
    edit_lines(out, MGG_V, lambda L: [L[0], L[2], L[1], *L[3:]])
    with pytest.raises(VerificationError):
        verify_processed(raw, out)


def test_tamper_valid_start_after_end(copy):
    raw, out = copy
    rid, a, b = valid_rows(out)[0]
    edit_lines(out, CONT_V, lambda L: [L[0], f"{rid},{b},{a}", *L[2:]])
    with pytest.raises(VerificationError, match="valid period"):
        verify_processed(raw, out)


# manifest 값 변조 (결과 파일은 그대로)


def _set(path, value):
    def fn(m):
        d = m
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = value

    return fn


MANIFEST_TAMPERS = {
    "amount_sum": ("amount_sums", "sdb1_i_pt_pmntdtl.pmnt_amt"),
    "amount_sum_cont": ("amount_sums", "sdb1_i_ct_cont.ct_py_amt"),
    "null_count": ("null_conversions", "sdb1_i_ct_cont.ct_rst_dt"),
    "null_count_vctm": ("null_conversions", "sdb1_i_pt_vctm.join_sn"),
    "out_rows": ("output_files", "sdb1_i_pt_pmnt.csv", "rows"),
    "valid_rows": ("output_files", "sdb1_i_ct_cont_valid.csv", "rows"),
    "src_rows": ("source_files", "SDB1_I_PT_PMNT.csv", "rows"),
}


@pytest.mark.parametrize("name", list(MANIFEST_TAMPERS))
def test_tamper_manifest_numbers(copy, name):
    raw, out = copy
    path = MANIFEST_TAMPERS[name]
    cur = json.loads((out / "manifest.json").read_bytes())
    d = cur
    for k in path:
        d = d[k]
    edit_manifest(out, _set(path, d + 1))
    with pytest.raises(VerificationError, match="manifest"):
        verify_processed(raw, out)


@pytest.mark.parametrize(
    "path",
    [
        ("output_files", "sdb1_i_pt_pmnt.csv", "sha256"),
        ("output_files", "sdb1_i_ct_mgg_valid.csv", "sha256"),
        ("source_files", "SDB1_I_PT_ACCD.csv", "sha256"),
    ],
)
def test_tamper_manifest_hash(copy, path):
    raw, out = copy
    edit_manifest(out, _set(path, "0" * 64))
    with pytest.raises(VerificationError, match="manifest"):
        verify_processed(raw, out)


@pytest.mark.parametrize("which", ["first_ym", "last_ym"])
def test_tamper_manifest_valid_span(copy, which):
    raw, out = copy
    edit_manifest(out, _set(("valid_periods", "sdb1_i_ct_mgg_valid", which), "201901"))
    with pytest.raises(VerificationError, match="manifest"):
        verify_processed(raw, out)


def test_tamper_manifest_version_and_extra_keys(copy):
    raw, out = copy
    edit_manifest(out, _set(("format_version",), 2))
    with pytest.raises(PreprocessError, match="manifest"):
        verify_processed(raw, out)


def test_tamper_manifest_missing_entry(copy):
    raw, out = copy

    def drop(m):
        del m["amount_sums"]["sdb1_i_ct_mgg.mgg_amt_min"]

    edit_manifest(out, drop)
    with pytest.raises(PreprocessError, match="manifest"):
        verify_processed(raw, out)


def test_tamper_manifest_extra_entry(copy):
    raw, out = copy
    edit_manifest(out, lambda m: m["null_conversions"].update({"sdb1_i_pt_pmnt.pmnt_dt": 0}))
    with pytest.raises(PreprocessError, match="manifest"):
        verify_processed(raw, out)


def test_result_file_changed_without_refreshing_manifest_hash(copy):
    raw, out = copy
    i = col_idx(PMNTDTL, "pmnt_amt")
    edit_lines(out, PMNTDTL, lambda L: [L[0], set_field(L[1], i, "123456"), *L[2:]], fix=False)
    with pytest.raises(VerificationError):
        verify_processed(raw, out)


def test_hash_only_difference_is_still_caught(copy):
    raw, out = copy
    p = out / "sdb1_i_pt_pmnt.csv"
    p.write_bytes(p.read_bytes())  # 내용 같음
    verify_processed(raw, out)
    edit_manifest(out, _set(("output_files", "sdb1_i_pt_pmnt.csv", "sha256"), "f" * 64))
    with pytest.raises(VerificationError, match="manifest"):
        verify_processed(raw, out)


def test_raw_changed_after_processing_is_caught(copy):
    raw, out = copy
    p = raw.parent / "raw2"
    shutil.copytree(raw, p)
    f = p / "SDB1_I_PT_PMNT.csv"
    data = f.read_bytes()
    f.write_bytes(data.replace(b"\r\n", b"\r\n", 1)[:-2] + b"\r\n")  # 내용 같음
    verify_processed(p, out)
    f.write_bytes(data.replace(b"01", b"02", 1))
    with pytest.raises(VerificationError):
        verify_processed(p, out)


def test_raw_row_added_or_removed_is_caught(copy):
    raw, out = copy
    p = raw.parent / "raw3"
    shutil.copytree(raw, p)
    f = p / "SDB1_I_PT_VCTM.csv"
    lines = f.read_bytes().split(b"\r\n")
    f.write_bytes(b"\r\n".join(lines[:-2] + [b""]))
    with pytest.raises(VerificationError):
        verify_processed(p, out)
    f.write_bytes(b"\r\n".join(lines[:-1] + [lines[1], b""]))
    with pytest.raises(VerificationError):
        verify_processed(p, out)


def test_extra_or_missing_files_in_processed_dir(copy):
    raw, out = copy
    (out / "extra.txt").write_text("x")
    with pytest.raises(VerificationError, match="file set"):
        verify_processed(raw, out)
    (out / "extra.txt").unlink()
    (out / "sdb1_i_pt_pmnt.csv").unlink()
    with pytest.raises(VerificationError, match="file set"):
        verify_processed(raw, out)


def test_verify_error_messages_do_not_contain_row_values(copy):
    raw, out = copy
    i = col_idx(PMNT, "ins_gbn_cd")
    edit_lines(out, PMNT, lambda L: [L[0], set_field(L[1], i, "LEAKVAL"), *L[2:]])
    with pytest.raises(VerificationError) as ei:
        verify_processed(raw, out)
    assert_no_leak(ei.value, "LEAKVAL")
    edit_lines(out, PMNT, lambda L: [L[0], set_field(L[1], 0, "LEAKID"), *L[2:]])
    with pytest.raises(VerificationError) as ei:
        verify_processed(raw, out)
    assert_no_leak(ei.value, "LEAKID")


def test_verify_non_ascii_in_processed_file_does_not_leak(copy):
    raw, out = copy
    p = out / "sdb1_i_pt_pmnt.csv"
    data = p.read_bytes()
    p.write_bytes(data.replace(b"\n", b"\n\xc3\xa9", 1))
    with pytest.raises(VerificationError) as ei:
        verify_processed(raw, out)
    assert_no_leak(ei.value, "\u00e9")
    assert_no_leak(ei.value, "xc3")


# ---------------------------------------------------------------- CLI


def test_default_paths_come_from_file_location_not_cwd():
    agent = Path(pp.__file__).resolve().parents[3]
    assert pp.DEFAULT_RAW_DIR == agent / "data" / "raw"
    assert pp.DEFAULT_OUT_DIR == agent / "data" / "processed"
    assert (agent / "pyproject.toml").is_file()


def test_cli_prints_only_counts(tmp_path, capsys):
    raw = write_scenario_dir(tmp_path / "raw")
    rc = pp.main(["--raw", str(raw), "--out", str(tmp_path / "out")])
    assert rc == 0
    text = capsys.readouterr().out
    m = read_manifest(tmp_path / "out")
    for name, n in m.rows_by_table().items():
        assert re.search(rf"{name}\S*\s+{n}\b", text), name
    assert "NULL" in text
    for key, n in m.null_conversions.items():
        assert re.search(rf"{re.escape(key)}\S*\s+{n}\b", text), key
    assert str(tmp_path) not in text
    # 금액 합계나 해시 같은 다른 값은 출력하지 않는다
    assert "sha256" not in text.lower()


def test_cli_error_exit_code_2_without_traceback(tmp_path, capsys):
    raw = write_raw(tmp_path / "raw")
    (raw / "SDB1_I_PT_PMNT.csv").unlink()
    rc = pp.main(["--raw", str(raw), "--out", str(tmp_path / "out")])
    cap = capsys.readouterr()
    assert rc == 2
    assert "SDB1_I_PT_PMNT.csv" in cap.err and "Traceback" not in cap.err + cap.out


def test_cli_module_entry_works_from_any_cwd(tmp_path):
    raw = write_scenario_dir(tmp_path / "raw")
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    r = run_cli(raw, tmp_path / "out", cwd)
    assert r.returncode == 0, r.stderr
    assert "sdb1_i_ct_cont_valid" in r.stdout
    assert read_manifest(tmp_path / "out").format_version == 1
