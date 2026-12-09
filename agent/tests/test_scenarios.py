"""정답을 아는 테스트 사례(tests/scenarios.py) 검사.

기대값은 사례 데이터를 보고 손으로 계산한 상수다 (사례 코드로 다시 계산하지 않는다).
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter, defaultdict
from pathlib import Path

import pytest
from scenarios import SCENARIOS, write_scenario_csvs

from nl2sql_core.data.schema import SOURCE_TABLES, SOURCE_TABLES_BY_NAME, YM_COLUMNS

CSV_FILES = [t.csv_file for t in SOURCE_TABLES]

GBN_ALL = [f"{i:02d}" for i in range(1, 20)] + ["99"]
GBN_CONT = [f"{i:02d}" for i in range(1, 17)] + ["18", "19", "99"]
GIS = {"11", "21", "22", "23", "24", "25", "26", "31", "32", "33", "34", "35", "36", "37", "38"}
GIS |= {"39", "99"}
DRV_AUTO = {"01", "02", "03", "05", "06", "99"}
STAT = {f"{i:02d}" for i in range(1, 11)}
RESN_A = {"A1001", "A1005", "A1006", "A1007", "A1009", "A1010", "A9999"}
RESN_B = {"B2001", "B2002", "B2004", "B2005"}
RESN_C_PERSON = {"C1001", "C1002", "C1003", "C1005", "C1006"}
RESN_C_PROPERTY = {"C1008", "C1009"}
RESN_D = {"D1001", "D1002"}
JDG = {"01", "02", "03", "11", "12", "13", "21", "22"}


# ---------------------------------------------------------------- 도우미


def load(path: Path) -> dict[str, list[dict[str, str]]]:
    out = {}
    for t in SOURCE_TABLES:
        with open(path / t.csv_file, newline="", encoding="ascii") as f:
            out[t.name] = list(csv.DictReader(f))
    return out


def digest(path: Path) -> dict[str, str]:
    return {
        t.csv_file: hashlib.sha256((path / t.csv_file).read_bytes()).hexdigest()
        for t in SOURCE_TABLES
    }


def sig_digits(n: int) -> int:
    return len(str(abs(n)).rstrip("0"))


R = "sdb1_i_ct_rlps"
C = "sdb1_i_ct_cont"
M = "sdb1_i_ct_mgg"
A = "sdb1_i_pt_accd"
PC = "sdb1_i_pt_cont"
PM = "sdb1_i_pt_pmnt"
PD = "sdb1_i_pt_pmntdtl"
V = "sdb1_i_pt_vctm"
KEY7 = ("ACCD_SN", "REQ_SN", "SCTR_CD", "POL_SN", "VCTM_SN", "PMNT_RESN_CD", "PMNT_DT")


def k7(r):
    return tuple(r[c] for c in KEY7)


def k2(r):
    return (r["ACCD_SN"], r["REQ_SN"])


@pytest.fixture(scope="module")
def small_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("scenarios")
    write_scenario_csvs(d)
    return d


@pytest.fixture(scope="module")
def data(small_dir):
    return load(small_dir)


# ---------------------------------------------------------------- 형식


def test_write_returns_counts_and_only_eight_files(tmp_path):
    counts = write_scenario_csvs(tmp_path)
    assert set(counts) == {t.name for t in SOURCE_TABLES}
    for t in SOURCE_TABLES:
        text = (tmp_path / t.csv_file).read_bytes().decode("ascii")
        assert text.count("\r\n") - 1 == counts[t.name]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(CSV_FILES)
    assert sum(counts.values()) == 298


def test_same_bytes_twice(tmp_path, small_dir):
    write_scenario_csvs(tmp_path / "again")
    assert digest(tmp_path / "again") == digest(small_dir)


def test_existing_csv_is_not_overwritten_and_nothing_written(tmp_path):
    existing = tmp_path / SOURCE_TABLES[3].csv_file
    existing.write_bytes(b"real")
    with pytest.raises(FileExistsError):
        write_scenario_csvs(tmp_path)
    assert existing.read_bytes() == b"real"
    assert [p.name for p in tmp_path.iterdir()] == [SOURCE_TABLES[3].csv_file]


@pytest.mark.parametrize("table", SOURCE_TABLES, ids=lambda t: t.name)
def test_file_format_matches_schema(small_dir, table):
    raw = (small_dir / table.csv_file).read_bytes()
    raw.decode("ascii")
    assert b'"' not in raw
    assert raw.endswith(b"\r\n")
    assert raw.count(b"\n") == raw.count(b"\r\n") == raw.count(b"\r")
    lines = raw.decode("ascii").split("\r\n")[:-1]
    assert lines[0] == ",".join(table.column_names)
    ncol = len(table.columns)
    month_re = re.compile(r"^[0-9]{4}(0[1-9]|1[0-2])$")
    for line in lines[1:]:
        fields = line.split(",")
        assert len(fields) == ncol
        for col, v in zip(table.columns, fields, strict=True):
            if col.kind == "bigint":
                assert re.fullmatch(r"-?[0-9]+", v), (col.name, v)
            elif col.kind == "ym_flag":
                assert v in ("0", "1")
            elif col.kind == "month":
                assert month_re.match(v), (col.name, v)
            else:
                assert 1 <= len(v) <= col.max_length
                if v.strip() == "":
                    assert (table.name, col.name, v) == (V, "JOIN_SN_TYP", " ")


def test_only_blank_is_vctm_typ_for_join_sn_zero(data):
    for t, rows in data.items():
        for r in rows:
            for k, v in r.items():
                if v.strip() == "":
                    assert t == V and k == "JOIN_SN_TYP" and v == " " and r["JOIN_SN"] == "0"
    zero = [r for r in data[V] if r["JOIN_SN"] == "0"]
    assert zero and all(r["JOIN_SN_TYP"] == " " for r in zero)
    assert all(r["JOIN_SN_TYP"] == "1" for r in data[V] if r["JOIN_SN"] != "0")


def test_ym_columns_are_schema_25_months(small_dir):
    for name in (C, M):
        header = (small_dir / SOURCE_TABLES_BY_NAME[name].csv_file).read_bytes().split(b"\r\n")[0]
        cols = header.decode().split(",")
        assert tuple(cols[-25:]) == YM_COLUMNS


def test_code_values_and_leading_zeros(data):
    for r in data[R]:
        assert r["SCTR_CD"] in {"03", "06", "08"}
        assert r["JOIN_SN_TYP"] == "1" and r["IS_ME"] == "0"
        assert r["CT_RLPS_GBN_CD"] in {"C", "I"}
        assert r["CT_IN_RLTN_CD"] in {"01", "02", "03", "05", "06", "99"}
        assert r["GIS_CD"] in GIS
    for r in data[C]:
        assert r["INS_GBN_CD"] in GBN_CONT and r["INS_CT_STAT_CD"] in STAT
        assert r["CT_PY_CYCLE_CD"] in {"01", "02", "03", "99"}
        assert r["CT_JDGMT_CD"] in {"01", "02", "03", "04", "05", "06", "07", "99"}
        assert r["CT_CHNL_CD"] in {"01", "02", "03", "04", "05", "06", "07", "99"}
    for r in data[PC]:
        assert r["INS_GBN_CD"] in GBN_ALL
    for r in data[PM]:
        assert r["INS_GBN_CD"] in GBN_ALL and r["PMNT_JDGMNT_CD"] in JDG
        assert r["IS_PMNT_INVST"] in {"0", "1"}
    for r in data[M]:
        assert (r["MGG_GRP_CD"], r["MGG_CD"])[1].startswith(r["MGG_GRP_CD"])


# ---------------------------------------------------------------- 관계 규칙


def test_rlps_relations(data):
    by_pol = defaultdict(list)
    for r in data[R]:
        by_pol[r["POL_SN"]].append(r)
    assert all({x["CT_RLPS_GBN_CD"] for x in rows} == {"C", "I"} for rows in by_pol.values())
    # 사례의 계약은 모두 계약자와 피보험자가 같은 사람이다
    same = diff = 0
    for rows in by_pol.values():
        c = {x["JOIN_SN"] for x in rows if x["CT_RLPS_GBN_CD"] == "C"}
        i = {x["JOIN_SN"] for x in rows if x["CT_RLPS_GBN_CD"] == "I"}
        same += c == i
        diff += c != i
    assert same == len(by_pol) == 21 and diff == 0


def test_com_sn_rules(data):
    owner = {}
    for rows in (data[R], data[A]):
        for r in rows:
            assert owner.setdefault(r["COM_SN"], r["JOIN_SN"]) == r["JOIN_SN"]
    per_person = defaultdict(set)
    for r in data[R]:
        per_person[r["JOIN_SN"]].add(r["COM_SN"])
    assert any(len(v) >= 2 for v in per_person.values())
    # 같은 사람의 청구와 계약관계자에서 같은 보험사는 같은 COM_SN
    rlps = {(r["JOIN_SN"], r["POL_SN"]): r["COM_SN"] for r in data[R] if r["CT_RLPS_GBN_CD"] == "I"}
    pcs = defaultdict(list)
    for r in data[PC]:
        pcs[k2(r)].append(r["POL_SN"])
    checked = 0
    for r in data[A]:
        coms = {rlps[(r["JOIN_SN"], p)] for p in pcs[k2(r)] if (r["JOIN_SN"], p) in rlps}
        if coms:
            checked += 1
            assert r["COM_SN"] in coms
    assert checked >= 10


def test_cont_relations(data):
    rlps_pols = {r["POL_SN"] for r in data[R]}
    assert {r["POL_SN"] for r in data[C]} <= rlps_pols
    assert all(r["INS_GBN_CD"] != "17" for r in data[C])
    rows_by_pol = Counter(r["POL_SN"] for r in data[C])
    assert max(rows_by_pol.values()) >= 2
    assert Counter(r["INS_CT_STAT_CD"] for r in data[C]).keys() == {"02", "04", "07"}
    never = "999912"
    for r in data[C]:
        assert "200612" <= r["CT_CNCLS_DT"] <= "202006"
        assert r["CT_CNCLS_DT"] <= r["CT_ST_DT"]
        if r["CT_END_DT"] != never:
            assert r["CT_ST_DT"] <= r["CT_END_DT"]
        if r["INS_CT_STAT_CD"] == "07":
            assert r["CT_TRMNT_DT"] != never and r["CT_ST_DT"] <= r["CT_TRMNT_DT"]
        if r["INS_CT_STAT_CD"] == "04":
            assert r["CT_EFCTV_DT"] != never
            assert r["CT_RST_DT"] == never
        if r["CT_RST_DT"] != never:
            assert r["CT_EFCTV_DT"] != never and r["CT_EFCTV_DT"] < r["CT_RST_DT"]
    for col in ("CT_END_DT", "CT_TRMNT_DT", "CT_EFCTV_DT", "CT_RST_DT"):
        assert any(r[col] == never for r in data[C])
    assert any(r["CT_END_DT"] == "210002" for r in data[C])
    assert any("202006" < r["CT_END_DT"] < never for r in data[C])
    assert any(r["INS_CT_STAT_CD"] == "07" and r["YM_202006"] == "1" for r in data[C])
    assert any(r["INS_CT_STAT_CD"] == "04" and r["YM_202006"] == "1" for r in data[C])
    # 같은 달에 YM=1인 행이 2개 이상인 POL_SN
    doubled = False
    by_pol = defaultdict(list)
    for r in data[C]:
        by_pol[r["POL_SN"]].append(r)
    for rows in by_pol.values():
        for col in YM_COLUMNS:
            doubled |= sum(r[col] == "1" for r in rows) >= 2
    assert doubled


def test_mgg_relations(data):
    insured = {(r["JOIN_SN"], r["POL_SN"]) for r in data[R] if r["CT_RLPS_GBN_CD"] == "I"}
    assert len(data[M]) > 0
    for r in data[M]:
        assert (r["JOIN_SN"], r["POL_SN"]) in insured
        lo, hi, tot, cnt = (
            int(r[k]) for k in ("MGG_AMT_MIN", "MGG_AMT_MAX", "MGG_AMT_SUM", "MGG_CNT")
        )
        assert lo <= hi <= tot and cnt >= 1
    codes = {(r["MGG_GRP_CD"], r["MGG_CD"]) for r in data[M]}
    assert codes == {("A1", "A1100")}


def accident_is_auto(data):
    auto = defaultdict(bool)
    for r in data[PC]:
        auto[k2(r)] |= r["INS_GBN_CD"] == "17"
    return auto


def test_accd_relations(data):
    keys = [k2(r) for r in data[A]]
    assert len(keys) == len(set(keys))
    assert len({r["ACCD_SN"] for r in data[A]}) < len(keys)
    pc_keys = {k2(r) for r in data[PC]}
    assert set(keys) <= pc_keys
    auto = accident_is_auto(data)
    insured = defaultdict(set)
    for r in data[R]:
        if r["CT_RLPS_GBN_CD"] == "I":
            insured[r["POL_SN"]].add(r["JOIN_SN"])
    pcs = defaultdict(list)
    for r in data[PC]:
        pcs[k2(r)].append(r["POL_SN"])
    n_auto = 0
    for r in data[A]:
        assert r["FST_RPT_DT"] >= r["ACCD_DT"]
        assert r["JOIN_SN_TYP"] == "1" and r["IS_ME"] == "0" and r["GIS_CD"] in GIS
        if auto[k2(r)]:
            n_auto += 1
            assert r["IN_DRV_RLTN_CD"] in DRV_AUTO and r["ACCD_GIS_CD"] in GIS
        else:
            assert (r["ACCD_GIS_CD"], r["IN_DRV_RLTN_CD"]) == ("99", "00")
        for p in pcs[k2(r)]:
            if p in insured:
                assert r["JOIN_SN"] in insured[p]
    assert n_auto > 5
    assert any(r["IN_DRV_RLTN_CD"] not in ("99", "00") for r in data[A])
    reqs = defaultdict(set)
    for r in data[A]:
        reqs[r["ACCD_SN"]].add(r["REQ_SN"])
    assert max(len(v) for v in reqs.values()) >= 2
    for r in data[A]:
        assert "201806" <= r["ACCD_DT"] <= r["FST_RPT_DT"] <= "202006"


def test_vctm_relations(data):
    keys = [(r["ACCD_SN"], r["REQ_SN"], r["VCTM_SN"]) for r in data[V]]
    assert len(keys) == len(set(keys))
    assert len({r["VCTM_SN"] for r in data[V]}) < len(keys)
    zero_accs = {r["ACCD_SN"] for r in data[V] if r["JOIN_SN"] == "0"}
    assert len(zero_accs) >= 2


def test_pmnt_relations(data):
    vctm = {(r["ACCD_SN"], r["REQ_SN"], r["VCTM_SN"]) for r in data[V]}
    accd = {k2(r): r for r in data[A]}
    pc = {(r["ACCD_SN"], r["REQ_SN"], r["POL_SN"]): r["INS_GBN_CD"] for r in data[PC]}
    for r in data[PM]:
        assert (r["ACCD_SN"], r["REQ_SN"], r["VCTM_SN"]) in vctm
        assert pc[(r["ACCD_SN"], r["REQ_SN"], r["POL_SN"])] == r["INS_GBN_CD"]
        if k2(r) in accd:
            assert r["PMNT_DT"] >= accd[k2(r)]["FST_RPT_DT"]
        g, resn = r["INS_GBN_CD"], r["PMNT_RESN_CD"]
        if g == "17":
            assert resn in RESN_C_PERSON | RESN_C_PROPERTY
        elif g == "19":
            assert resn in RESN_D
        elif g == "18":
            assert resn == "E9999"
        elif g == "16":
            assert resn in RESN_B
        else:
            assert resn in RESN_A | RESN_B
    pm7 = Counter(k7(r) for r in data[PM])
    assert any(n > 1 for n in pm7.values())
    full = Counter(tuple(r.values()) for r in data[PM])
    assert any(n > 1 for n in full.values())
    by7 = defaultdict(set)
    for r in data[PM]:
        by7[k7(r)].add(r["PMNT_JDGMNT_CD"])
    assert any(len(v) > 1 for v in by7.values())
    pm_keys = set(pm7)
    for r in data[PD]:
        assert k7(r) in pm_keys
    dfull = Counter(tuple(r.values()) for r in data[PD])
    assert any(n > 1 for n in dfull.values())
    rfull = Counter(tuple(r.values()) for r in data[R])
    assert any(n > 1 for n in rfull.values())


def test_pmntdtl_codes_and_amounts(data):
    pm_resn_ok = {
        "A": {"01"},
        "B": {"01"},
        "D": {"31", "32"},
        "E": {"41"},
    }
    for r in data[PD]:
        resn, code = r["PMNT_RESN_CD"], r["PMNT_RESN_DTL_CD"]
        if resn[0] == "C":
            ok = {"14", "15", "16", "17", "18"} if resn in RESN_C_PROPERTY else {"11", "12", "13"}
        else:
            ok = pm_resn_ok[resn[0]]
        assert code in ok, (resn, code)
        assert sig_digits(int(r["PMNT_AMT"])) <= 2
    amts = [int(r["PMNT_AMT"]) for r in data[PD]]
    assert 0 in amts and min(amts) < 0 and max(amts) > 1000
    pm_by7 = defaultdict(list)
    for r in data[PM]:
        pm_by7[k7(r)].append(r["PMNT_JDGMNT_CD"])
    pos_refund = [
        r for r in data[PD] if int(r["PMNT_AMT"]) > 0 and set(pm_by7[k7(r)]) & {"21", "22"}
    ]
    assert pos_refund
    assert any(int(r["PMNT_AMT"]) < 0 and "22" in pm_by7[k7(r)] for r in data[PD])
    assert Counter(r["PMNT_JDGMNT_CD"] for r in data[PM]).keys() >= JDG


def test_months_default_range(data):
    for r in data[PM]:
        assert "201806" <= r["PMNT_DT"] <= "202006"


# ---------------------------------------------------------------- SCENARIOS


EXPECTED_NAMES = {
    "multi_payment",
    "pmnt_join_inflation",
    "exact_duplicates",
    "refund_and_zero_amounts",
    "victim_links",
    "three_requests",
    "r1_boundary",
    "held_contracts",
    "unlinked_claim",
    "pending_and_exempt",
    "bodily_and_property",
    "same_month_multi_insurance",
    "multiple_com_sn",
    "multi_insurance_type_claim",
}


def test_scenarios_public_and_immutable():
    assert set(SCENARIOS) == EXPECTED_NAMES
    for s in SCENARIOS.values():
        assert re.search(r"[가-힣]", s.description)
        assert s.ids and s.expected
    with pytest.raises(TypeError):
        SCENARIOS["x"] = None  # type: ignore[index]
    with pytest.raises(TypeError):
        SCENARIOS["multi_payment"].expected["true_sum"] = 1  # type: ignore[index]
    with pytest.raises(AttributeError):
        SCENARIOS["multi_payment"].name = "x"  # type: ignore[misc]


def rows_of(data, table, **kw):
    return [r for r in data[table] if all(r[k] == str(v) for k, v in kw.items())]


def test_scenario_1_multi_payment(data):
    a = 90_000_101
    pm = rows_of(data, PM, ACCD_SN=a)
    dtl = rows_of(data, PD, ACCD_SN=a)
    assert (len(pm), len(dtl)) == (3, 4)
    assert sorted(int(r["PMNT_AMT"]) for r in dtl) == [100, 200, 300, 400]
    # 참값: 100 + 200 + 300 + 400
    assert sum(int(r["PMNT_AMT"]) for r in dtl) == 1000
    # 2개 키 조인: PMNT 3행 x PMNTDTL 4행 = 12행, 각 상세금액이 3번씩 -> 3000
    join2 = [d for p in pm for d in dtl if k2(p) == k2(d)]
    assert len(join2) == 12 and sum(int(d["PMNT_AMT"]) for d in join2) == 3000
    join7 = [d for p in pm for d in dtl if k7(p) == k7(d)]
    assert len(join7) == 4 and sum(int(d["PMNT_AMT"]) for d in join7) == 1000
    exp = SCENARIOS["multi_payment"].expected
    assert (exp["true_sum"], exp["inflated_sum_2key"]) == (1000, 3000)


def test_scenario_2_join_inflation_with_7_keys(data):
    a = 90_000_201
    pm = rows_of(data, PM, ACCD_SN=a)
    dtl = rows_of(data, PD, ACCD_SN=a)
    assert (len(pm), len(dtl)) == (2, 1)
    assert len({k7(r) for r in pm}) == 1
    assert {r["PMNT_JDGMNT_CD"] for r in pm} == {"01", "11"}
    assert int(dtl[0]["PMNT_AMT"]) == 500  # 참값
    join7 = [d for p in pm for d in dtl if k7(p) == k7(d)]
    assert sum(int(d["PMNT_AMT"]) for d in join7) == 1000  # 부푼 값
    exp = SCENARIOS["pmnt_join_inflation"].expected
    assert (exp["true_sum"], exp["inflated_sum_7key"]) == (500, 1000)


def test_scenario_3_exact_duplicates(data):
    a = 90_000_301
    pm = rows_of(data, PM, ACCD_SN=a)
    dtl = rows_of(data, PD, ACCD_SN=a)
    rl = rows_of(data, R, POL_SN=900_000_301)
    assert len(pm) == 2 and pm[0] == pm[1]
    assert len(dtl) == 2 and dtl[0] == dtl[1] and dtl[0]["PMNT_AMT"] == "700"
    assert len(rl) == 3
    assert len({tuple(r.values()) for r in rl}) == 2
    assert sum(int(r["PMNT_AMT"]) for r in dtl) == 1400
    assert sum(int(r["PMNT_AMT"]) for r in {tuple(r.items()): r for r in dtl}.values()) == 700
    # 7개 키 조인: PMNT 2 x PMNTDTL 2 = 4행 x 700
    assert sum(int(d["PMNT_AMT"]) for p in pm for d in dtl if k7(p) == k7(d)) == 2800
    exp = SCENARIOS["exact_duplicates"].expected
    assert (exp["pmntdtl_sum_raw"], exp["pmntdtl_sum_distinct"], exp["join7_sum_raw"]) == (
        1400,
        700,
        2800,
    )
    assert (exp["rlps_rows"], exp["rlps_distinct_rows"]) == (3, 2)


def test_scenario_4_refund_and_zero(data):
    a = 90_000_401
    pm = rows_of(data, PM, ACCD_SN=a)
    dtl = rows_of(data, PD, ACCD_SN=a)
    assert (len(pm), len(dtl)) == (5, 5)
    jdg_of = {k7(p): p["PMNT_JDGMNT_CD"] for p in pm}
    pairs = Counter((jdg_of[k7(d)], int(d["PMNT_AMT"])) for d in dtl)
    assert pairs == Counter(
        {("01", 1200): 1, ("22", -300): 1, ("22", 400): 1, ("21", 500): 1, ("03", 0): 1}
    )
    assert sum(int(d["PMNT_AMT"]) for d in dtl) == 1800
    exp = SCENARIOS["refund_and_zero_amounts"].expected
    assert (exp["total"], exp["negative_rows"], exp["positive_refund_rows"], exp["zero_rows"]) == (
        1800,
        1,
        2,
        1,
    )


def test_scenario_5_victim_links(data):
    x, y, z, w = 9_000_501, 9_000_502, 9_000_503, 9_000_504
    a1, a2, a3 = 90_000_501, 90_000_502, 90_000_503
    vc = {a: rows_of(data, V, ACCD_SN=a) for a in (a1, a2, a3)}
    # JOIN_SN=0 이 서로 다른 사고 3건에 나온다
    zero_accs = {str(a) for a, rows in vc.items() for r in rows if r["JOIN_SN"] == "0"}
    assert zero_accs == {str(a1), str(a2), str(a3)}
    # 같은 실제 피해자 Z 가 두 사고에 나온다
    z_accs = {r["ACCD_SN"] for rows in vc.values() for r in rows if r["JOIN_SN"] == str(z)}
    assert z_accs == {str(a1), str(a2)}
    # X 와 Y 는 서로의 사고에서 피해자
    assert {r["JOIN_SN"] for r in vc[a1]} >= {str(y)}
    assert {r["JOIN_SN"] for r in vc[a2]} >= {str(x)}
    ins = {r["ACCD_SN"]: r["JOIN_SN"] for a in (a1, a2, a3) for r in rows_of(data, A, ACCD_SN=a)}
    assert ins == {str(a1): str(x), str(a2): str(y), str(a3): str(w)}
    # 피해자별 금액
    victim_of = {(r["ACCD_SN"], r["VCTM_SN"]): r["JOIN_SN"] for rows in vc.values() for r in rows}
    amt = Counter()
    for a in (a1, a2, a3):
        for d in rows_of(data, PD, ACCD_SN=a):
            amt[victim_of[(d["ACCD_SN"], d["VCTM_SN"])]] += int(d["PMNT_AMT"])
    assert amt == Counter({"0": 100 + 400 + 700, str(z): 300 + 600, str(x): 500, str(y): 200})
    exp = SCENARIOS["victim_links"].expected
    assert exp["amount_by_victim_join_sn"][0] == 1200 and exp["amount_by_victim_join_sn"][z] == 900


def test_scenario_6_three_requests(data):
    a = 90_000_601
    assert [r["REQ_SN"] for r in rows_of(data, A, ACCD_SN=a)] == ["1", "2", "3"]
    dtl = rows_of(data, PD, ACCD_SN=a)
    assert {r["REQ_SN"]: int(r["PMNT_AMT"]) for r in dtl} == {"1": 100, "2": 200, "3": 300}
    assert sum(int(r["PMNT_AMT"]) for r in dtl) == 600
    assert len(rows_of(data, PC, ACCD_SN=a)) == 3 and len(rows_of(data, V, ACCD_SN=a)) == 3
    exp = SCENARIOS["three_requests"].expected
    assert (exp["request_count"], exp["total"]) == (3, 600)


def r1_counts(data, join_sn):
    auto = accident_is_auto(data)
    rows = [
        r
        for r in data[A]
        if r["JOIN_SN"] == str(join_sn) and "201807" <= r["ACCD_DT"] <= "202006" and auto[k2(r)]
    ]
    return len({k2(r) for r in rows}), len({r["ACCD_SN"] for r in rows})


def test_scenario_7_r1_boundary(data):
    assert r1_counts(data, 9_000_701) == (5, 5)
    assert r1_counts(data, 9_000_702) == (4, 4)
    assert r1_counts(data, 9_000_703) == (5, 4)
    for j in (9_000_701, 9_000_702, 9_000_703):
        assert all("201807" <= r["ACCD_DT"] <= "202006" for r in data[A] if r["JOIN_SN"] == str(j))
        assert len(rows_of(data, A, JOIN_SN=j)) == {9_000_701: 5, 9_000_702: 4, 9_000_703: 5}[j]
    exp = SCENARIOS["r1_boundary"].expected
    assert exp["five"] == {"join_sn": 9_000_701, "accd_sn_count": 5, "pair_count": 5}
    assert exp["four"] == {"join_sn": 9_000_702, "accd_sn_count": 4, "pair_count": 4}
    assert exp["four_by_accd_five_by_pair"] == {
        "join_sn": 9_000_703,
        "accd_sn_count": 4,
        "pair_count": 5,
    }


def test_scenario_8_held_contracts(data):
    pols = [900_000_800 + i for i in range(1, 7)]
    rows = [r for r in data[C] if int(r["POL_SN"]) in pols]
    assert len(rows) == 11
    live = [r for r in rows if r["YM_202006"] == "1"]
    assert len(live) == 7
    assert len({r["POL_SN"] for r in live}) == 6
    stat = defaultdict(set)
    for r in live:
        stat[r["INS_CT_STAT_CD"]].add(r["POL_SN"])
    assert stat["02"] == {str(p) for p in (900_000_801, 900_000_803, 900_000_804, 900_000_805)}
    assert stat["07"] == {str(p) for p in (900_000_802, 900_000_803)}
    assert stat["04"] == {"900000806"}
    # 같은 달에 YM=1인 행이 2개: 803 의 202006
    p803 = [r for r in rows if r["POL_SN"] == "900000803"]
    assert len(p803) == 2 and all(r["YM_202006"] == "1" for r in p803)
    assert {r["INS_CT_STAT_CD"] for r in p803} == {"02", "07"}
    # 종기월 999912
    assert [r["CT_END_DT"] for r in rows if r["POL_SN"] == "900000804"] == ["999912"]
    # 부활 이력이 있는 실효 계약 805 와 없는 실효 계약 806
    p805 = [r for r in rows if r["POL_SN"] == "900000805"]
    assert sorted(r["INS_CT_STAT_CD"] for r in p805) == ["02", "02", "04"]
    revived = [r for r in p805 if r["CT_RST_DT"] != "999912"]
    assert len(revived) == 1 and revived[0]["CT_EFCTV_DT"] == "201907"
    assert revived[0]["CT_RST_DT"] == "201909" and revived[0]["INS_CT_STAT_CD"] == "02"
    p806 = [r for r in rows if r["POL_SN"] == "900000806"]
    assert [r["INS_CT_STAT_CD"] for r in p806 if r["CT_EFCTV_DT"] != "999912"] == ["04"]
    assert all(r["CT_RST_DT"] == "999912" for r in p806)
    # 한 사람이 보유
    assert {r["JOIN_SN"] for r in data[R] if int(r["POL_SN"]) in pols} == {"9000801"}
    exp = SCENARIOS["held_contracts"].expected
    assert (exp["rows_ym_202006"], exp["policies_ym_202006"], exp["normal_policies_202006"]) == (
        7,
        6,
        4,
    )


def test_scenario_9_unlinked_claim(data):
    accd = {k2(r) for r in data[A]}
    key = ("90000901", "1")
    assert key not in accd
    assert len(rows_of(data, PC, ACCD_SN=90_000_901)) == 1
    assert len(rows_of(data, V, ACCD_SN=90_000_901)) == 1
    pm = rows_of(data, PM, ACCD_SN=90_000_901)
    dtl = rows_of(data, PD, ACCD_SN=90_000_901)
    assert len(pm) == 1 and len(dtl) == 1 and int(dtl[0]["PMNT_AMT"]) == 800
    rlps_pols = {r["POL_SN"] for r in data[R]}
    for p in ("900000901", "900000902"):
        assert p not in rlps_pols
        assert any(r["POL_SN"] == p and r["INS_GBN_CD"] == "17" for r in data[PC])
        assert not any(r["POL_SN"] == p for r in data[C])
    assert ("90000902", "1") in accd
    exp = SCENARIOS["unlinked_claim"].expected
    assert exp["orphan_amount"] == 800


def test_scenario_10_pending_exempt_property_multi_com(data):
    # 미결 / 면책
    pend = rows_of(data, PM, ACCD_SN=90_001_001)
    assert [r["PMNT_JDGMNT_CD"] for r in pend] == ["12"]
    assert rows_of(data, PD, ACCD_SN=90_001_001) == []
    ex = rows_of(data, PM, ACCD_SN=90_001_002)
    assert [r["PMNT_JDGMNT_CD"] for r in ex] == ["13"]
    assert [int(r["PMNT_AMT"]) for r in rows_of(data, PD, ACCD_SN=90_001_002)] == [0]
    # 대인 + 대물
    a = 90_001_101
    victim = {r["VCTM_SN"]: r["JOIN_SN"] for r in rows_of(data, V, ACCD_SN=a)}
    assert victim == {"1": "9001102", "2": "9001103", "3": "9001101"}
    by_v = {
        r["VCTM_SN"]: (r["PMNT_RESN_CD"], int(r["PMNT_AMT"])) for r in rows_of(data, PD, ACCD_SN=a)
    }
    assert by_v == {"1": ("C1001", 900), "2": ("C1008", 400), "3": ("C1005", 250)}
    assert sum(v[1] for v in by_v.values()) == 1550
    # 같은 달 다른 보험으로 두 번 청구
    c1 = rows_of(data, A, ACCD_SN=90_001_201)[0]
    c2 = rows_of(data, A, ACCD_SN=90_001_202)[0]
    assert c1["JOIN_SN"] == c2["JOIN_SN"] == "9001201"
    assert c1["ACCD_DT"] == c2["ACCD_DT"] == "201912"
    g1 = rows_of(data, PC, ACCD_SN=90_001_201)[0]["INS_GBN_CD"]
    g2 = rows_of(data, PC, ACCD_SN=90_001_202)[0]["INS_GBN_CD"]
    assert {g1, g2} == {"05", "16"}
    assert (
        sum(
            int(r["PMNT_AMT"])
            for a in (90_001_201, 90_001_202)
            for r in rows_of(data, PD, ACCD_SN=a)
        )
        == 700
    )
    # 한 사람이 여러 COM_SN
    j = 9_001_301
    coms = {r["COM_SN"] for r in rows_of(data, R, JOIN_SN=j)}
    assert coms == {"90013010", "90013011", "90013012"}
    assert len(rows_of(data, R, JOIN_SN=j, COM_SN=90_013_011)) == 4  # 계약 2건 x (C, I)
    assert rows_of(data, A, ACCD_SN=90_001_301)[0]["COM_SN"] == "90013010"
    assert rows_of(data, A, ACCD_SN=90_001_302)[0]["COM_SN"] == "90013011"
    assert SCENARIOS["multiple_com_sn"].expected["com_sn_count"] == 3


def test_scenario_ids_present_in_data(data):
    """SCENARIOS 에 적힌 식별자가 실제 데이터에 있다."""
    for s in SCENARIOS.values():
        accds = s.ids.get("accd_sn", ())
        for a in accds:
            assert any(r["ACCD_SN"] == str(a) for r in data[PC]), (s.name, a)
        for p in s.ids.get("pol_sn", ()):
            assert any(r["POL_SN"] == str(p) for r in data[PC] + data[R]), (s.name, p)
        for j in s.ids.get("join_sn", ()):
            assert any(r["JOIN_SN"] == str(j) for t in (R, A, V) for r in data[t]), (s.name, j)


def test_amount_units_are_thousand_won(data):
    """금액 컬럼은 모두 천원 단위다."""
    assert {r["CT_PY_AMT"] for r in data[C]} == {"100"}
    for r in data[M]:
        assert (r["MGG_AMT_MIN"], r["MGG_AMT_MAX"], r["MGG_AMT_SUM"]) == ("10000", "20000", "30000")
    amts = [int(r["PMNT_AMT"]) for r in data[PD]]
    assert min(amts) == -300 and max(amts) == 1200
    assert all(abs(a) <= 99_000 for a in amts)
