"""보험 테이블의 컬럼 정의: 원본 구조(SOURCE_TABLES)와 DB 구조(TABLES).

- `SOURCE_TABLES`: 원본 CSV 8개 그대로 (원본 컬럼명·순서·파일명, YM_ 25개 포함).
- `TABLES`: DB 테이블 10개이며 전처리 CSV의 구조이기도 하다. `SOURCE_TABLES`에서 유도한다.
  모든 테이블의 첫 컬럼은 `row_id`(원본 행 순서)이고, ct_cont·ct_mgg에서 YM_ 컬럼을 빼는 대신
  유효기간 테이블(`*_valid`)이 붙는다. 부모 테이블이 자식(유효기간)보다 먼저 온다.
  전처리 CSV 파일명은 `{테이블명}.csv`, 헤더는 소문자 DB 컬럼명이다.

DDL(`sql/001_insurance_tables.sql`), 전처리, 합성 데이터 생성기, 적재기가 함께 쓴다.
컬럼 이름은 원본 표기(대문자)이고, DB 이름은 `db_name`(소문자)이다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

ColumnKind = Literal["bigint", "code", "month", "ym_flag"]

MONTH_LENGTH = 6  # YYYYMM

# 월별 가로 컬럼: 201806 ~ 202006 (25개월)
YM_MONTHS: tuple[str, ...] = tuple(
    f"{y}{m:02d}"
    for y in range(2018, 2021)
    for m in range(1, 13)
    if "201806" <= f"{y}{m:02d}" <= "202006"
)
YM_COLUMNS: tuple[str, ...] = tuple(f"YM_{m}" for m in YM_MONTHS)


@dataclass(frozen=True)
class Column:
    name: str  # 원본 표기 (대문자)
    kind: ColumnKind
    max_length: int | None = None  # code, month 만
    nullable: bool = True

    @property
    def db_name(self) -> str:
        return self.name.lower()

    @property
    def pg_type(self) -> str:
        if self.kind == "bigint":
            return "BIGINT"
        if self.kind == "ym_flag":
            return "SMALLINT"
        return f"VARCHAR({self.max_length})"


@dataclass(frozen=True)
class Table:
    name: str  # DB 테이블 이름 (소문자)
    korean_name: str
    csv_file: str
    columns: tuple[Column, ...]
    parent: str | None = None  # 유효기간 테이블이면 부모 테이블 이름

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    @property
    def db_column_names(self) -> tuple[str, ...]:
        return tuple(c.db_name for c in self.columns)


def _b(name: str, nullable: bool = True) -> Column:
    return Column(name, "bigint", nullable=nullable)


def _id(name: str) -> Column:
    return Column(name, "bigint", nullable=False)


def _c(name: str, n: int) -> Column:
    return Column(name, "code", n)


def _m(name: str) -> Column:
    return Column(name, "month", MONTH_LENGTH)


def _ym() -> tuple[Column, ...]:
    return tuple(Column(n, "ym_flag", nullable=False) for n in YM_COLUMNS)


SOURCE_TABLES: tuple[Table, ...] = (
    Table(
        "sdb1_i_ct_rlps",
        "보험계약관계자정보",
        "SDB1_I_CT_RLPS.csv",
        (
            _id("JOIN_SN"),
            _c("JOIN_SN_TYP", 1),
            _c("SCTR_CD", 2),
            _b("COM_SN"),
            _c("IS_ME", 1),
            _id("POL_SN"),
            _c("CT_RLPS_GBN_CD", 1),
            _c("CT_IN_RLTN_CD", 2),
            _c("IS_INDIV", 1),
            _c("GIS_CD", 2),
        ),
    ),
    Table(
        "sdb1_i_ct_cont",
        "보험계약정보",
        "SDB1_I_CT_CONT_PVT.csv",
        (
            _c("SCTR_CD", 2),
            _id("POL_SN"),
            _c("IS_GRP_INS", 1),
            _c("INS_GBN_CD", 2),
            _c("INS_CT_STAT_CD", 2),
            _m("CT_CNCLS_DT"),
            _m("CT_TRMNT_DT"),
            _m("CT_ST_DT"),
            _m("CT_END_DT"),
            _m("CT_EFCTV_DT"),
            _m("CT_RST_DT"),
            _b("CT_PY_AMT"),
            _c("CT_PY_CYCLE_CD", 2),
            _b("CT_PY_PD"),
            _c("IS_CT_DIGNS", 1),
            _c("CT_JDGMT_CD", 2),
            _c("CT_CHNL_CD", 2),
            *_ym(),
        ),
    ),
    Table(
        "sdb1_i_ct_mgg",
        "보험담보정보",
        "SDB1_I_CT_MGG_PVT.csv",
        (
            _id("JOIN_SN"),
            _c("JOIN_SN_TYP", 1),
            _c("SCTR_CD", 2),
            _id("POL_SN"),
            _c("MGG_GRP_CD", 3),
            _c("MGG_CD", 5),
            _b("MGG_CNT"),
            _b("MGG_AMT_SUM"),
            _b("MGG_AMT_MAX"),
            _b("MGG_AMT_MIN"),
            *_ym(),
        ),
    ),
    Table(
        "sdb1_i_pt_accd",
        "청구사고정보",
        "SDB1_I_PT_ACCD.csv",
        (
            _id("JOIN_SN"),
            _c("JOIN_SN_TYP", 1),
            _c("SCTR_CD", 2),
            _b("COM_SN"),
            _c("IS_ME", 1),
            _id("ACCD_SN"),
            _id("REQ_SN"),
            _c("IS_INDIV", 1),
            _c("GIS_CD", 2),
            _m("ACCD_DT"),
            _m("FST_RPT_DT"),
            _c("ACCD_GIS_CD", 2),
            _c("IN_DRV_RLTN_CD", 2),
        ),
    ),
    Table(
        "sdb1_i_pt_cont",
        "청구계약정보",
        "SDB1_I_PT_CONT.csv",
        (
            _c("SCTR_CD", 2),
            _id("ACCD_SN"),
            _id("REQ_SN"),
            _id("POL_SN"),
            _c("IS_GRP_INS", 1),
            _c("INS_GBN_CD", 2),
            _m("CT_CNCLS_DT"),
            _m("CT_ST_DT"),
            _m("CT_END_DT"),
            _c("CT_IN_RLTN_CD", 2),
            _c("CT_CHNL_CD", 2),
        ),
    ),
    Table(
        "sdb1_i_pt_pmnt",
        "청구지급사유정보",
        "SDB1_I_PT_PMNT.csv",
        (
            _id("ACCD_SN"),
            _id("REQ_SN"),
            _c("SCTR_CD", 2),
            _id("POL_SN"),
            _c("INS_GBN_CD", 2),
            _id("VCTM_SN"),
            _c("PMNT_RESN_CD", 5),
            _m("PMNT_DT"),
            _c("IS_PMNT_INVST", 1),
            _c("PMNT_JDGMNT_CD", 2),
        ),
    ),
    Table(
        "sdb1_i_pt_pmntdtl",
        "청구지급상세사유정보",
        "SDB1_I_PT_PMNTDTL.csv",
        (
            _id("ACCD_SN"),
            _id("REQ_SN"),
            _c("SCTR_CD", 2),
            _id("POL_SN"),
            _id("VCTM_SN"),
            _c("PMNT_RESN_CD", 5),
            _m("PMNT_DT"),
            _c("PMNT_RESN_DTL_CD", 2),
            _b("PMNT_DTL_SN"),
            _id("PMNT_AMT"),
        ),
    ),
    Table(
        "sdb1_i_pt_vctm",
        "청구피해자물정보",
        "SDB1_I_PT_VCTM.csv",
        (
            _id("ACCD_SN"),
            _id("REQ_SN"),
            _id("VCTM_SN"),
            _b("JOIN_SN", nullable=False),
            _c("JOIN_SN_TYP", 1),
            _c("IS_INDIV", 1),
        ),
    ),
)

SOURCE_TABLES_BY_NAME: dict[str, Table] = {t.name: t for t in SOURCE_TABLES}

# ---- DB 구조 (원본에서 유도) ----

VALID_SUFFIX = "_valid"
VALID_KOREAN_NAMES: dict[str, str] = {
    "sdb1_i_ct_cont": "보험계약 유효기간",
    "sdb1_i_ct_mgg": "보험담보 유효기간",
}
# 원본에서 NOT NULL 이지만 DB에서는 NULL 을 허용하는 컬럼 (표본 밖 피해자의 JOIN_SN)
_DB_NULLABLE: frozenset[tuple[str, str]] = frozenset({("sdb1_i_pt_vctm", "JOIN_SN")})

ROW_ID = Column("ROW_ID", "bigint", nullable=False)
VALID_START_YM = Column("VALID_START_YM", "month", MONTH_LENGTH, nullable=False)
VALID_END_YM = Column("VALID_END_YM", "month", MONTH_LENGTH, nullable=False)


def _has_ym(table: Table) -> bool:
    return any(c.kind == "ym_flag" for c in table.columns)


def _db_table(src: Table) -> Table:
    cols = [ROW_ID]
    for c in src.columns:
        if c.kind == "ym_flag":
            continue
        if (src.name, c.name) in _DB_NULLABLE:
            c = replace(c, nullable=True)
        cols.append(c)
    return Table(src.name, src.korean_name, f"{src.name}.csv", tuple(cols))


def _valid_table(src: Table) -> Table:
    name = src.name + VALID_SUFFIX
    return Table(
        name,
        VALID_KOREAN_NAMES[src.name],
        f"{name}.csv",
        (ROW_ID, VALID_START_YM, VALID_END_YM),
        parent=src.name,
    )


def _build_tables() -> tuple[Table, ...]:
    out: list[Table] = []
    for src in SOURCE_TABLES:
        out.append(_db_table(src))
        if _has_ym(src):
            out.append(_valid_table(src))
    return tuple(out)


TABLES: tuple[Table, ...] = _build_tables()
TABLES_BY_NAME: dict[str, Table] = {t.name: t for t in TABLES}
VALID_TABLE_OF: dict[str, str] = {t.parent: t.name for t in TABLES if t.parent is not None}
