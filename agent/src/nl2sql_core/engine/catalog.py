"""지표·차원 → 테이블·식 연결표. 컴파일러는 이 표에 있는 조각만 SQL에 쓴다 (허용 목록).

식과 테이블 이름은 모두 이 파일의 상수다. IR 의 문자열은 여기서 찾는 키로만 쓰인다.
alias: a = sdb1_i_pt_accd, p = 지표의 기준 테이블(pmnt 또는 pmntdtl).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Family = Literal["accident", "payment"]

ACCD = "sdb1_i_pt_accd"
VCTM = "sdb1_i_pt_vctm"
PMNT = "sdb1_i_pt_pmnt"
PMNTDTL = "sdb1_i_pt_pmntdtl"


@dataclass(frozen=True)
class MetricDef:
    id: str
    label: str
    family: Family
    table: str  # 기준 테이블
    expr: str  # SELECT 식 (별칭 a 또는 p 사용)
    extra_where: str | None = None  # 기준 테이블에 거는 고정 조건
    rules: tuple[str, ...] = ()
    empty_value: int | None = 0  # 묶음 없는 집계에서 조건에 맞는 행이 없을 때 채우는 값


@dataclass(frozen=True)
class DimensionDef:
    id: str
    label: str
    family: Family  # 이 계열의 테이블에 직접 있는 컬럼인가
    column: str
    table: str | None = None  # 설정되면 이 테이블 기준 지표에서만 쓸 수 있다
    rules: tuple[str, ...] = ()  # 이 차원으로 묶을 때 적용되는 규칙 (근거 문구)


METRICS: dict[str, MetricDef] = {
    m.id: m
    for m in (
        MetricDef(
            "claim_count",
            "청구 건수",
            "accident",
            ACCD,
            "COUNT(DISTINCT (a.accd_sn, a.req_sn))",
            rules=("청구 건수는 (사고번호, 청구번호) 쌍을 중복 없이 센다",),
        ),
        MetricDef(
            "accident_count",
            "사고 건수",
            "accident",
            ACCD,
            "COUNT(DISTINCT a.accd_sn)",
            rules=("사고 건수는 사고번호를 중복 없이 센다",),
        ),
        MetricDef(
            "investigated_claim_count",
            "지급조사 청구 건수",
            "payment",
            PMNT,
            "COUNT(DISTINCT (p.accd_sn, p.req_sn))",
            extra_where="p.is_pmnt_invst = '1'",
            rules=("지급조사 청구 건수는 지급조사 여부가 1인 청구를 중복 없이 센다",),
        ),
        MetricDef(
            "paid_count",
            "지급 건수",
            "payment",
            PMNT,
            "COUNT(DISTINCT (p.accd_sn, p.req_sn))",
            extra_where="p.pmnt_jdgmnt_cd IN ('01', '02')",
            rules=(
                "지급 건수는 심사결과가 지급(01)·일부지급(02)인 기록이 하나라도 있는 청구를 "
                "중복 없이 센다 (한 청구에 결과가 여러 개일 수 있어 지급+부지급 건수가 "
                "청구 건수보다 클 수 있다)",
            ),
        ),
        MetricDef(
            "denied_count",
            "부지급 건수",
            "payment",
            PMNT,
            "COUNT(DISTINCT (p.accd_sn, p.req_sn))",
            extra_where="p.pmnt_jdgmnt_cd = '03'",
            rules=(
                "부지급 건수는 심사결과가 부지급(03)인 기록이 하나라도 있는 청구를 "
                "중복 없이 센다 (한 청구에 결과가 여러 개일 수 있어 지급+부지급 건수가 "
                "청구 건수보다 클 수 있다)",
            ),
        ),
        MetricDef(
            "paid_amount_sum",
            "지급액 합계(천원)",
            "payment",
            PMNTDTL,
            "CAST(SUM(p.pmnt_amt) AS BIGINT)",
            empty_value=None,  # 빈 집합의 합계는 결측 (시맨틱 카탈로그와 동일)
            rules=(
                "지급액은 지급상세(pt_pmntdtl)에서만 더한다 (심사결과 테이블과 JOIN하면 부푼다)",
                "환수는 데이터에서 음수로 구분되지 않아 기록된 금액을 그대로 더한다",
            ),
        ),
    )
}

DIMENSIONS: dict[str, DimensionDef] = {
    d.id: d
    for d in (
        DimensionDef("accident_month", "사고발생월", "accident", "accd_dt"),
        DimensionDef("payment_month", "지급월", "payment", "pmnt_dt"),
        DimensionDef(
            "insurance_type",
            "보험종류",
            "payment",
            "ins_gbn_cd",
            table=PMNT,
            rules=(
                "한 청구가 보험종류 여러 개에 걸리면 각 보험종류에 한 번씩 세어져, "
                "보험종류별 건수의 합이 전체 건수보다 클 수 있다",
            ),
        ),
    )
}

# 기간 기준(date_type) → 지원 여부. contract_start_month 는 아직 지원하지 않는다.
PERIOD_RULES: dict[str, str] = {
    "accident_month": "기간은 사고발생월(accd_dt) 기준으로 건다",
    "payment_month": "기간은 지급월(pmnt_dt) 기준으로 건다",
}
