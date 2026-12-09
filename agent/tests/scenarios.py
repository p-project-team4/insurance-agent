"""정답을 아는 테스트 사례 14개 (SCENARIOS)와 CSV 쓰기.

사례 행은 실제 파일과 같은 이름·헤더·형식(쉼표, CRLF, ASCII, 따옴표 없음)의 CSV 8개로 쓸 수 있다.
금액은 모두 천원 단위다. 사례는 손으로 합계를 계산할 수 있게 작게 만들었다.
사례 번호 k 의 식별자는 `기준값 + k*100 + n` 이다 (사례 10 이후는 k 가 10, 11, 12, 13, 14).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from nl2sql_core.data.schema import SOURCE_TABLES, SOURCE_TABLES_BY_NAME, YM_MONTHS

JOIN_SN_BASE = 9_000_000
ACCD_SN_BASE = 90_000_000
POL_SN_BASE = 900_000_000
COM_SN_BASE = 90_000_000

NEVER = "999912"  # 해당 없음을 뜻하는 월 값


class RowFactory:
    """컬럼 이름으로 행을 만든다. 스키마(schema.py)의 컬럼 순서를 그대로 따른다."""

    def __init__(self, table_name: str) -> None:
        table = SOURCE_TABLES_BY_NAME[table_name]
        self.name = table_name
        self._names = table.column_names
        self._index = {n: i for i, n in enumerate(self._names)}
        ym = [i for i, c in enumerate(table.columns) if c.kind == "ym_flag"]
        self._ym_start = ym[0] if ym else None
        self._n_plain = self._ym_start if self._ym_start is not None else len(self._names)

    def __call__(self, ym: list[str] | None = None, **values: Any) -> tuple[Any, ...]:
        row: list[Any] = [None] * len(self._names)
        for key, value in values.items():
            row[self._index[key]] = value  # 없는 컬럼이면 KeyError
        if len(values) != self._n_plain or (ym is None) != (self._ym_start is None):
            raise ValueError(f"{self.name}: 컬럼 값이 모자라거나 남는다")
        if ym is not None:
            row[self._ym_start :] = ym
        return tuple(row)


_F = {t.name: RowFactory(t.name) for t in SOURCE_TABLES}
RLPS, CONT, MGG, ACCD, PTCONT, PMNT, PMNTDTL, VCTM = (
    _F[n]
    for n in (
        "sdb1_i_ct_rlps",
        "sdb1_i_ct_cont",
        "sdb1_i_ct_mgg",
        "sdb1_i_pt_accd",
        "sdb1_i_pt_cont",
        "sdb1_i_pt_pmnt",
        "sdb1_i_pt_pmntdtl",
        "sdb1_i_pt_vctm",
    )
)

_ROWS: dict[str, list[tuple[Any, ...]]] = {t.name: [] for t in SOURCE_TABLES}


def _add(factory: RowFactory, **values: Any) -> None:
    _ROWS[factory.name].append(factory(**values))


def _flags(lo: str, hi: str) -> list[str]:
    return ["1" if lo <= m <= hi else "0" for m in YM_MONTHS]


def _j(k: int, n: int) -> int:
    return JOIN_SN_BASE + k * 100 + n


def _a(k: int, n: int) -> int:
    return ACCD_SN_BASE + k * 100 + n


def _p(k: int, n: int) -> int:
    return POL_SN_BASE + k * 100 + n


def _com(join_sn: int, slot: int = 0) -> int:
    """사례 인물의 기관일련번호. 같은 slot 은 같은 보험사."""
    return COM_SN_BASE + (join_sn - JOIN_SN_BASE) * 10 + slot


def _policy(
    pol: int,
    insured: int,
    *,
    gbn: str,
    sctr: str = "06",
    slot: int = 0,
    end: str = "202601",
    segments: list[dict[str, str]] | None = None,
    mgg: tuple[str, str] = ("201806", "202006"),
    contractor_rows: int = 1,
) -> None:
    """계약 1건: RLPS(C, I), CONT(상태별 행), MGG 1행. 계약자는 피보험자 본인."""
    for typ, times in (("C", contractor_rows), ("I", 1)):
        for _ in range(times):
            _add(
                RLPS,
                JOIN_SN=insured,
                JOIN_SN_TYP="1",
                SCTR_CD=sctr,
                COM_SN=_com(insured, slot),
                IS_ME="0",
                POL_SN=pol,
                CT_RLPS_GBN_CD=typ,
                CT_IN_RLTN_CD="01",
                IS_INDIV="1",
                GIS_CD="11",
            )
    for seg in segments or [{"stat": "02", "lo": "201806", "hi": "202006"}]:
        _add(
            CONT,
            ym=_flags(seg["lo"], seg["hi"]),
            SCTR_CD=sctr,
            POL_SN=pol,
            IS_GRP_INS="0",
            INS_GBN_CD=gbn,
            INS_CT_STAT_CD=seg["stat"],
            CT_CNCLS_DT="201601",
            CT_TRMNT_DT=seg.get("trmnt", NEVER),
            CT_ST_DT="201601",
            CT_END_DT=end,
            CT_EFCTV_DT=seg.get("efctv", NEVER),
            CT_RST_DT=seg.get("rst", NEVER),
            CT_PY_AMT=100,  # 천원
            CT_PY_CYCLE_CD="01",
            CT_PY_PD=120,
            IS_CT_DIGNS="0",
            CT_JDGMT_CD="01",
            CT_CHNL_CD="01",
        )
    _add(
        MGG,
        ym=_flags(*mgg),
        JOIN_SN=insured,
        JOIN_SN_TYP="1",
        SCTR_CD=sctr,
        POL_SN=pol,
        MGG_GRP_CD="A1",
        MGG_CD="A1100",
        MGG_CNT=2,
        MGG_AMT_SUM=30_000,  # 천원
        MGG_AMT_MAX=20_000,
        MGG_AMT_MIN=10_000,
    )


def _claim(
    insured: int,
    accd: int,
    req: int,
    *,
    accd_dt: str,
    fst: str,
    pols: list[tuple[int, str]],
    victims: list[tuple[int, int]],
    slot: int = 0,
    sctr: str = "06",
    auto: bool = False,
    with_accd: bool = True,
) -> None:
    """청구 1건 (ACCD_SN, REQ_SN): ACCD, PT_CONT, VCTM. with_accd=False 면 ACCD 행이 없다."""
    if with_accd:
        _add(
            ACCD,
            JOIN_SN=insured,
            JOIN_SN_TYP="1",
            SCTR_CD=sctr,
            COM_SN=_com(insured, slot),
            IS_ME="0",
            ACCD_SN=accd,
            REQ_SN=req,
            IS_INDIV="1",
            GIS_CD="11",
            ACCD_DT=accd_dt,
            FST_RPT_DT=fst,
            ACCD_GIS_CD="11" if auto else "99",
            IN_DRV_RLTN_CD="01" if auto else "00",
        )
    for pol, gbn in pols:
        _add(
            PTCONT,
            SCTR_CD=sctr,
            ACCD_SN=accd,
            REQ_SN=req,
            POL_SN=pol,
            IS_GRP_INS="0",
            INS_GBN_CD=gbn,
            CT_CNCLS_DT="201601",
            CT_ST_DT="201601",
            CT_END_DT="202601",
            CT_IN_RLTN_CD="01",
            CT_CHNL_CD="01",
        )
    for vsn, victim in victims:
        _add(
            VCTM,
            ACCD_SN=accd,
            REQ_SN=req,
            VCTM_SN=vsn,
            JOIN_SN=victim,
            JOIN_SN_TYP="1" if victim else " ",
            IS_INDIV="1",
        )


def _pay(
    accd: int,
    req: int,
    pol: int,
    gbn: str,
    vsn: int,
    resn: str,
    dt: str,
    jdg: str,
    amounts: tuple[int, ...] | None,
    *,
    dtl_code: str = "01",
    sctr: str = "06",
    pmnt_times: int = 1,
    dtl_times: int = 1,
) -> None:
    """지급사유 1행(PMNT)과 금액 행들(PMNTDTL). 7개 공통 컬럼은 같은 값으로 쓴다."""
    for _ in range(pmnt_times):
        _add(
            PMNT,
            ACCD_SN=accd,
            REQ_SN=req,
            SCTR_CD=sctr,
            POL_SN=pol,
            INS_GBN_CD=gbn,
            VCTM_SN=vsn,
            PMNT_RESN_CD=resn,
            PMNT_DT=dt,
            IS_PMNT_INVST="0",
            PMNT_JDGMNT_CD=jdg,
        )
    for sn, amount in enumerate(amounts or (), start=1):
        for _ in range(dtl_times):
            _add(
                PMNTDTL,
                ACCD_SN=accd,
                REQ_SN=req,
                SCTR_CD=sctr,
                POL_SN=pol,
                VCTM_SN=vsn,
                PMNT_RESN_CD=resn,
                PMNT_DT=dt,
                PMNT_RESN_DTL_CD=dtl_code,
                PMNT_DTL_SN=sn,
                PMNT_AMT=amount,
            )


# ------------------------------------------------------------------ 사례 데이터

# 1. 다중 지급: 같은 (ACCD_SN, REQ_SN)에 PMNT 3행 + PMNTDTL 4행
_J1, _A1, _P1 = _j(1, 1), _a(1, 1), _p(1, 1)
_policy(_P1, _J1, gbn="16")
_claim(_J1, _A1, 1, accd_dt="201910", fst="201910", pols=[(_P1, "16")], victims=[(1, _J1)])
_pay(_A1, 1, _P1, "16", 1, "B2001", "201910", "01", (100, 200))
_pay(_A1, 1, _P1, "16", 1, "B2002", "201910", "01", (300,))
_pay(_A1, 1, _P1, "16", 1, "B2001", "201911", "02", (400,))

# 2. 7개 컬럼으로 조인해도 부푼다: 심사결과만 다른 PMNT 2행 + PMNTDTL 1행
_J2, _A2, _P2 = _j(2, 1), _a(2, 1), _p(2, 1)
_policy(_P2, _J2, gbn="05")
_claim(_J2, _A2, 1, accd_dt="201911", fst="201912", pols=[(_P2, "05")], victims=[(1, _J2)])
_pay(_A2, 1, _P2, "05", 1, "A1001", "202001", "01", (500,))
_pay(_A2, 1, _P2, "05", 1, "A1001", "202001", "11", None)

# 3. 완전히 같은 행: RLPS(계약자 행 2번), PMNT 2번, PMNTDTL 2번
_J3, _A3, _P3 = _j(3, 1), _a(3, 1), _p(3, 1)
_policy(_P3, _J3, gbn="02", contractor_rows=2)
_claim(_J3, _A3, 1, accd_dt="201908", fst="201908", pols=[(_P3, "02")], victims=[(1, _J3)])
_pay(_A3, 1, _P3, "02", 1, "A1005", "201909", "01", (700,), pmnt_times=2, dtl_times=2)

# 4. 환수 음수, 환입·환수인데 양수, 0원(부지급)
_J4, _A4, _P4 = _j(4, 1), _a(4, 1), _p(4, 1)
_policy(_P4, _J4, gbn="16")
_claim(_J4, _A4, 1, accd_dt="201908", fst="201908", pols=[(_P4, "16")], victims=[(1, _J4)])
_pay(_A4, 1, _P4, "16", 1, "B2001", "201909", "01", (1200,))
_pay(_A4, 1, _P4, "16", 1, "B2001", "202001", "22", (-300,))
_pay(_A4, 1, _P4, "16", 1, "B2002", "202001", "22", (400,))
_pay(_A4, 1, _P4, "16", 1, "B2004", "202001", "21", (500,))
_pay(_A4, 1, _P4, "16", 1, "B2005", "201909", "03", (0,))

# 5. 피해자 연결: 표본 밖(0), 같은 피해자 Z 가 두 사고, X 와 Y 가 서로의 사고에서 피해자
_X, _Y, _Z, _W = (_j(5, n) for n in (1, 2, 3, 4))
for _n, _insured, _victims, _amts in (
    (1, _X, [(1, 0), (2, _Y), (3, _Z)], (100, 200, 300)),
    (2, _Y, [(1, 0), (2, _X), (3, _Z)], (400, 500, 600)),
    (3, _W, [(1, 0)], (700,)),
):
    _acc, _pol = _a(5, _n), _p(5, _n)  # 자동차 계약은 RLPS 에 없다
    _claim(
        _insured,
        _acc,
        1,
        accd_dt="201909",
        fst="201909",
        pols=[(_pol, "17")],
        victims=_victims,
        slot=0,
        auto=True,
    )
    for (_vsn, _), _amt in zip(_victims, _amts, strict=True):
        _pay(_acc, 1, _pol, "17", _vsn, "C1001", "201910", "01", (_amt,), dtl_code="11")

# 6. 하나의 ACCD_SN 에 REQ_SN 3개
_J6, _A6, _P6 = _j(6, 1), _a(6, 1), _p(6, 1)
_policy(_P6, _J6, gbn="03")
for _req, _fst, _amt in ((1, "201904", 100), (2, "201905", 200), (3, "201906", 300)):
    _claim(_J6, _A6, _req, accd_dt="201904", fst=_fst, pols=[(_P6, "03")], victims=[(1, _J6)])
    _pay(_A6, _req, _P6, "03", 1, "A1001", _fst, "01", (_amt,))

# 7. R1 경계: 2018-07 ~ 2020-06 자동차 사고 5건 / 4건 / (ACCD_SN 4건, REQ 포함 5건)
for _n, _months in (
    (1, ("201807", "201810", "201901", "201905", "202006")),
    (2, ("201808", "201911", "202003", "202006")),
    (3, ("201809", "201909", "202002", "202006")),
):
    _jp = _j(7, _n)
    _policy(_p(7, 90 + _n), _jp, gbn="01")
    for _i, _m in enumerate(_months, start=1):
        _acc, _pol = _a(7, _n * 10 + _i), _p(7, _n * 10 + _i)
        _reqs = (1, 2) if (_n, _i) == (3, 1) else (1,)
        for _req in _reqs:
            _fst = _m if _req == 1 else "201810"
            _claim(
                _jp,
                _acc,
                _req,
                accd_dt=_m,
                fst=_fst,
                pols=[(_pol, "17")],
                victims=[(1, 0)],
                auto=True,
            )
            _pay(_acc, _req, _pol, "17", 1, "C1001", _fst, "01", (100,), dtl_code="11")

# 8. 보유 계약
_J8 = _j(8, 1)
_NORMAL = [{"stat": "02", "lo": "201806", "hi": "202006"}]
_policy(_p(8, 1), _J8, gbn="02", end="210002", segments=_NORMAL)  # 정상, 종기월 210002
_policy(
    _p(8, 2),
    _J8,
    gbn="02",
    segments=[
        {"stat": "02", "lo": "201806", "hi": "201909"},
        {"stat": "07", "trmnt": "201910", "lo": "201910", "hi": "202006"},
    ],
    mgg=("201806", "201909"),
)
_policy(  # 같은 달(202006)에 YM=1 인 행이 2개
    _p(8, 3),
    _J8,
    gbn="03",
    segments=[
        {"stat": "02", "lo": "201806", "hi": "202006"},
        {"stat": "07", "trmnt": "202006", "lo": "202006", "hi": "202006"},
    ],
    mgg=("201806", "202005"),
)
_policy(_p(8, 4), _J8, gbn="03", end=NEVER, segments=_NORMAL)  # CT_END_DT = 999912
_policy(  # 실효 후 부활
    _p(8, 5),
    _J8,
    gbn="05",
    segments=[
        {"stat": "02", "lo": "201806", "hi": "201906"},
        {"stat": "04", "efctv": "201907", "lo": "201907", "hi": "201908"},
        {"stat": "02", "efctv": "201907", "rst": "201909", "lo": "201909", "hi": "202006"},
    ],
)
_policy(  # 실효 후 부활 없음
    _p(8, 6),
    _J8,
    gbn="05",
    segments=[
        {"stat": "02", "lo": "201806", "hi": "201905"},
        {"stat": "04", "efctv": "201906", "lo": "201906", "hi": "202006"},
    ],
    mgg=("201806", "201905"),
)

# 9. ACCD 에 없는 청구 + RLPS 에 없는 자동차 POL_SN
_J91, _J92 = _j(9, 1), _j(9, 2)
_A91, _A92, _PA91, _PA92 = _a(9, 1), _a(9, 2), _p(9, 1), _p(9, 2)
_claim(
    _J91,
    _A91,
    1,
    accd_dt="201912",
    fst="201912",
    pols=[(_PA91, "17")],
    victims=[(1, _J91)],
    auto=True,
    with_accd=False,
)
_pay(_A91, 1, _PA91, "17", 1, "C1001", "201912", "01", (800,), dtl_code="11")
_claim(
    _J92,
    _A92,
    1,
    accd_dt="201912",
    fst="201912",
    pols=[(_PA92, "17")],
    victims=[(1, 0)],
    auto=True,
)
_pay(_A92, 1, _PA92, "17", 1, "C1008", "202001", "01", (600,), dtl_code="14")

# 10a. 미결(12)과 면책(13)
_J10, _P10 = _j(10, 1), _p(10, 1)
_policy(_P10, _J10, gbn="16")
for _n, _jdg, _amts in ((1, "12", None), (2, "13", (0,))):
    _claim(
        _J10,
        _a(10, _n),
        1,
        accd_dt="202001",
        fst="202001",
        pols=[(_P10, "16")],
        victims=[(1, _J10)],
    )
    _pay(_a(10, _n), 1, _P10, "16", 1, "B2001", "202002", _jdg, _amts)

# 10b. 대인과 대물이 함께 있는 사고
_J111, _J112, _J113 = _j(11, 1), _j(11, 2), _j(11, 3)
_A11, _PA11 = _a(11, 1), _p(11, 1)
_claim(
    _J111,
    _A11,
    1,
    accd_dt="201911",
    fst="201911",
    pols=[(_PA11, "17")],
    victims=[(1, _J112), (2, _J113), (3, _J111)],
    auto=True,
)
_pay(_A11, 1, _PA11, "17", 1, "C1001", "201912", "01", (900,), dtl_code="11")
_pay(_A11, 1, _PA11, "17", 2, "C1008", "201912", "01", (400,), dtl_code="14")
_pay(_A11, 1, _PA11, "17", 3, "C1005", "201912", "01", (250,), dtl_code="13")

# 10c. 같은 달에 다른 보험으로 두 번 청구
_J12 = _j(12, 1)
_P121, _P122, _A121, _A122 = _p(12, 1), _p(12, 2), _a(12, 1), _a(12, 2)
_policy(_P121, _J12, gbn="05", sctr="03", slot=0)
_policy(_P122, _J12, gbn="16", sctr="06", slot=1)
_claim(
    _J12,
    _A121,
    1,
    accd_dt="201912",
    fst="201912",
    pols=[(_P121, "05")],
    victims=[(1, _J12)],
    slot=0,
    sctr="03",
)
_pay(_A121, 1, _P121, "05", 1, "A1001", "202001", "01", (300,), sctr="03")
_claim(
    _J12,
    _A122,
    1,
    accd_dt="201912",
    fst="201912",
    pols=[(_P122, "16")],
    victims=[(1, _J12)],
    slot=1,
)
_pay(_A122, 1, _P122, "16", 1, "B2001", "202001", "01", (400,))

# 10d. 한 사람이 여러 COM_SN (보험사 3곳, 계약 4건)
_J13 = _j(13, 1)
for _n, _gbn, _sctr, _slot in (
    (1, "01", "03", 0),
    (2, "05", "06", 1),
    (3, "16", "06", 1),
    (4, "02", "08", 2),
):
    _policy(_p(13, _n), _J13, gbn=_gbn, sctr=_sctr, slot=_slot)
for _n, _gbn, _sctr, _slot, _month in ((1, "01", "03", 0, "201911"), (2, "05", "06", 1, "201912")):
    _claim(
        _J13,
        _a(13, _n),
        1,
        accd_dt=_month,
        fst=_month,
        pols=[(_p(13, _n), _gbn)],
        victims=[(1, _J13)],
        slot=_slot,
        sctr=_sctr,
    )
    _pay(_a(13, _n), 1, _p(13, _n), _gbn, 1, "A1001", "202001", "01", (100,), sctr=_sctr)

# 10e. 한 청구에 보험종류가 다른 심사 기록: 05 에 지급(01)·미결(12), 16 에 일부지급(02)·부지급(03)
_J14, _A14 = _j(14, 1), _a(14, 1)
_P141, _P142 = _p(14, 1), _p(14, 2)
_claim(
    _J14,
    _A14,
    1,
    accd_dt="201912",
    fst="201912",
    pols=[(_P141, "05"), (_P142, "16")],
    victims=[(1, _J14)],
)
_pay(_A14, 1, _P141, "05", 1, "A1001", "202001", "01", (200,))
_pay(_A14, 1, _P141, "05", 1, "A1001", "202001", "12", None)
_pay(_A14, 1, _P142, "16", 1, "B2001", "202001", "02", (300,))
_pay(_A14, 1, _P142, "16", 1, "B2005", "202001", "03", (0,))


SCENARIO_ROWS: Mapping[str, tuple[tuple[Any, ...], ...]] = MappingProxyType(
    {name: tuple(rows) for name, rows in _ROWS.items()}
)


# ------------------------------------------------------------------ 공개 사례 설명


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    ids: Mapping[str, tuple[int, ...]]
    expected: Mapping[str, Any]


def _scenario(
    name: str, description: str, ids: dict[str, Any], expected: dict[str, Any]
) -> Scenario:
    return Scenario(
        name,
        description,
        MappingProxyType({k: tuple(v) for k, v in ids.items()}),
        MappingProxyType(expected),
    )


_LIST = [
    _scenario(
        "multi_payment",
        "다중 지급: 한 청구(ACCD_SN, REQ_SN)에 PMNT 3행과 PMNTDTL 4행이 있다. "
        "(ACCD_SN, REQ_SN) 두 키로만 조인하면 상세금액 합이 3배로 부푼다.",
        {"join_sn": [_J1], "accd_sn": [_A1], "pol_sn": [_P1]},
        {
            "true_sum": 1000,
            "inflated_sum_2key": 3000,
            "pmnt_rows": 3,
            "pmntdtl_rows": 4,
            "join_rows_2key": 12,
            "join_rows_7key": 4,
        },
    ),
    _scenario(
        "pmnt_join_inflation",
        "7개 컬럼으로 조인해도 부풀기: 심사결과(01, 11)만 다른 PMNT 2행에 "
        "PMNTDTL 1행(500)이 붙는다.",
        {"join_sn": [_J2], "accd_sn": [_A2], "pol_sn": [_P2]},
        {"true_sum": 500, "inflated_sum_7key": 1000, "pmnt_rows": 2, "pmntdtl_rows": 1},
    ),
    _scenario(
        "exact_duplicates",
        "완전히 같은 행: RLPS(계약자 행), PMNT, PMNTDTL(700)이 각각 2번 나온다.",
        {"join_sn": [_J3], "accd_sn": [_A3], "pol_sn": [_P3]},
        {
            "rlps_rows": 3,
            "rlps_distinct_rows": 2,
            "pmnt_rows": 2,
            "pmnt_distinct_rows": 1,
            "pmntdtl_rows": 2,
            "pmntdtl_sum_raw": 1400,
            "pmntdtl_sum_distinct": 700,
            "join7_sum_raw": 2800,
        },
    ),
    _scenario(
        "refund_and_zero_amounts",
        "음수 환수(22, -300), 양수인 환수(22, 400)와 환입(21, 500), "
        "0원 부지급(03)이 한 청구에 있다.",
        {"join_sn": [_J4], "accd_sn": [_A4], "pol_sn": [_P4]},
        {
            "total": 1800,
            "negative_rows": 1,
            "positive_refund_rows": 2,
            "zero_rows": 1,
            "pmnt_rows": 5,
        },
    ),
    _scenario(
        "victim_links",
        "피해자 연결: 피해자 JOIN_SN=0 이 사고 3건에 나오고, 같은 피해자 Z 가 사고 2건에 나오며, "
        "X 와 Y 는 서로의 사고에서 피해자다 (W 는 JOIN_SN=0 피해자 사고 1건).",
        {
            "join_sn": [_X, _Y, _Z, _W],
            "accd_sn": [_a(5, 1), _a(5, 2), _a(5, 3)],
            "pol_sn": [_p(5, 1), _p(5, 2), _p(5, 3)],
        },
        {
            "zero_victim_accd_sn": (_a(5, 1), _a(5, 2), _a(5, 3)),
            "repeated_victim": {"join_sn": _Z, "accd_sn": (_a(5, 1), _a(5, 2))},
            "mutual_victims": {"x": _X, "y": _Y},
            "amount_by_victim_join_sn": MappingProxyType({0: 1200, _Z: 900, _X: 500, _Y: 200}),
        },
    ),
    _scenario(
        "three_requests",
        "하나의 ACCD_SN 에 REQ_SN 3개(지급 100, 200, 300).",
        {"join_sn": [_J6], "accd_sn": [_A6], "pol_sn": [_P6]},
        {
            "request_count": 3,
            "total": 600,
            "amount_by_req": MappingProxyType({1: 100, 2: 200, 3: 300}),
        },
    ),
    _scenario(
        "r1_boundary",
        "R1 경계(2018-07~2020-06 자동차 사고 5건 이상): 5건인 사람, 4건인 사람, "
        "ACCD_SN 기준 4건이지만 (ACCD_SN, REQ_SN) 기준 5건인 사람. 셋 다 다른 사고는 없다.",
        {
            "join_sn": [_j(7, 1), _j(7, 2), _j(7, 3)],
            "accd_sn": [
                *(_a(7, 10 + i) for i in range(1, 6)),
                *(_a(7, 20 + i) for i in range(1, 5)),
                *(_a(7, 30 + i) for i in range(1, 5)),
            ],
        },
        {
            "window": ("201807", "202006"),
            "five": {"join_sn": _j(7, 1), "accd_sn_count": 5, "pair_count": 5},
            "four": {"join_sn": _j(7, 2), "accd_sn_count": 4, "pair_count": 4},
            "four_by_accd_five_by_pair": {"join_sn": _j(7, 3), "accd_sn_count": 4, "pair_count": 5},
        },
    ),
    _scenario(
        "held_contracts",
        "보유 계약(한 사람 6계약, CONT 11행): 정상 계약, 해지 계약, "
        "같은 달(202006)에 YM=1 인 행이 2개인 계약, CT_END_DT=999912, "
        "실효 후 부활 이력 있음(805), 부활 이력 없음(806). 801 의 종기월은 210002.",
        {"join_sn": [_J8], "pol_sn": [_p(8, n) for n in range(1, 7)]},
        {
            "cont_rows": 11,
            "rows_ym_202006": 7,
            "policies_ym_202006": 6,
            "normal_policies_202006": 4,
            "terminated_policies_202006": 2,
            "lapsed_policies_202006": 1,
            "double_month_policy": {"pol_sn": _p(8, 3), "month": "202006"},
            "end_999912_policy": _p(8, 4),
            "revived_policy": _p(8, 5),
            "lapsed_not_revived_policy": _p(8, 6),
        },
    ),
    _scenario(
        "unlinked_claim",
        "ACCD 에 없는 청구 (ACCD_SN, 1)의 PT_CONT, VCTM, PMNT, PMNTDTL(800)과, "
        "RLPS·CONT 에 없는 자동차 POL_SN 두 개.",
        {
            "join_sn": [_J91, _J92],
            "accd_sn": [_A91, _A92],
            "pol_sn": [_PA91, _PA92],
        },
        {"orphan_key": (_A91, 1), "orphan_amount": 800, "auto_pol_sn_not_in_rlps": (_PA91, _PA92)},
    ),
    _scenario(
        "pending_and_exempt",
        "미결(12) 청구는 PMNT 만 있고 PMNTDTL 이 없다. 면책(13) 청구는 PMNTDTL 금액이 0.",
        {"join_sn": [_J10], "accd_sn": [_a(10, 1), _a(10, 2)], "pol_sn": [_P10]},
        {
            "pending": {"accd_sn": _a(10, 1), "pmntdtl_rows": 0},
            "exempt": {"accd_sn": _a(10, 2), "amount": 0},
        },
    ),
    _scenario(
        "bodily_and_property",
        "대인과 대물이 함께 있는 자동차 사고: 피해자 1(대인, C1001) 900, "
        "피해자 2(대물, C1008) 400, 피해자 3(보험계약자 본인, C1005) 250.",
        {"join_sn": [_J111, _J112, _J113], "accd_sn": [_A11], "pol_sn": [_PA11]},
        {"amount_by_vctm_sn": MappingProxyType({1: 900, 2: 400, 3: 250}), "total": 1550},
    ),
    _scenario(
        "same_month_multi_insurance",
        "같은 사람이 같은 달(201912) 사고를 서로 다른 보험(05 와 16)으로 "
        "두 번 청구했다 (300, 400).",
        {"join_sn": [_J12], "accd_sn": [_A121, _A122], "pol_sn": [_P121, _P122]},
        {"accd_month": "201912", "ins_gbn_cd": ("05", "16"), "total": 700},
    ),
    _scenario(
        "multiple_com_sn",
        "한 사람이 보험사 3곳과 계약 4건을 가져 COM_SN 이 3개다. "
        "같은 보험사의 계약 2건은 같은 COM_SN.",
        {
            "join_sn": [_J13],
            "accd_sn": [_a(13, 1), _a(13, 2)],
            "pol_sn": [_p(13, n) for n in range(1, 5)],
        },
        {"com_sn_count": 3, "com_sn": tuple(_com(_J13, s) for s in range(3)), "rlps_rows": 8},
    ),
    _scenario(
        "multi_insurance_type_claim",
        "한 청구에 보험종류가 다른 심사 기록이 함께 있다: 보험종류 05 에 지급(01)과 미결(12), "
        "보험종류 16 에 일부지급(02)과 부지급(03). 보험종류별로 세면 한 청구가 두 번 잡힌다.",
        {"join_sn": [_J14], "accd_sn": [_A14], "pol_sn": [_P141, _P142]},
        {
            "claim_count": 1,
            "paid_count": 1,
            "denied_count": 1,
            "paid_count_by_ins_gbn": MappingProxyType({"05": 1, "16": 1}),
            "denied_count_by_ins_gbn": MappingProxyType({"16": 1}),
        },
    ),
]

SCENARIOS: Mapping[str, Scenario] = MappingProxyType({s.name: s for s in _LIST})


def write_scenario_csvs(out_dir: str | Path) -> dict[str, int]:
    """사례 행만 8개 CSV로 쓰고 테이블별 행 수를 돌려준다. 하나라도 있으면 쓰지 않는다."""
    out = Path(out_dir)
    existing = [t.csv_file for t in SOURCE_TABLES if (out / t.csv_file).exists()]
    if existing:
        raise FileExistsError(f"이미 있는 파일: {', '.join(existing)}")
    out.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for t in SOURCE_TABLES:
        lines = [",".join(t.column_names)]
        lines += [",".join(map(str, row)) for row in SCENARIO_ROWS[t.name]]
        (out / t.csv_file).write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
        counts[t.name] = len(SCENARIO_ROWS[t.name])
    return counts
