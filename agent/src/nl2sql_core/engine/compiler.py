"""Query IR → 파라미터 바인딩 SQL (결정론적).

LLM은 SQL을 쓰지 않는다. SQL 조각은 catalog.py 의 허용 목록과 이 파일의 상수뿐이고,
IR 의 값은 모두 %s 자리표시 + params 로 넘긴다 (psycopg 형식).

공용 규칙(항상): SELECT, FROM, WHERE(대상자·역할·기간·권한 범위).
부가 규칙(IR 에 있을 때만): GROUP BY. 그룹이 있으면 ORDER BY 로 순서를 고정한다.
"""

from __future__ import annotations

from dataclasses import dataclass

from nl2sql_core.contracts import EngineStatus, QueryIR, Scope
from nl2sql_core.engine.catalog import (
    ACCD,
    DIMENSIONS,
    METRICS,
    PERIOD_RULES,
    VCTM,
    DimensionDef,
    MetricDef,
)
from nl2sql_core.engine.errors import (
    BLOCK_SCOPE_VIOLATION,
    CLARIFY_NO_DATE_TYPE,
    RETRY_COMPILE_FAILED,
    CompileError,
)

_PERSON = "{a}.join_sn = %s AND {a}.join_sn_typ = '1'"
_VICTIM_SUB = (
    f"SELECT v.accd_sn, v.req_sn FROM {VCTM} v WHERE v.join_sn = %s AND v.join_sn_typ = '1'"
)


@dataclass(frozen=True)
class CompiledQuery:
    """컴파일 결과. params 는 sql 의 %s 순서와 같다."""

    sql: str
    params: tuple
    columns: list[str]
    applied_rules: list[str]
    tables: frozenset[str]


def _retry(message: str) -> CompileError:
    return CompileError(EngineStatus.RETRY, RETRY_COMPILE_FAILED, message)


def _target(ir: QueryIR, scope: Scope) -> int:
    """대상 번호를 숫자로 바꾸고 권한 범위를 확인한다. 메시지에 값을 넣지 않는다."""
    s = ir.subject
    blocked = CompileError(
        EngineStatus.BLOCK,
        BLOCK_SCOPE_VIOLATION,
        "대상이 허용된 조회 범위 밖이거나 형식이 틀립니다.",
    )
    if not (s.isascii() and s.isdigit()):
        raise blocked
    try:
        sn = int(s)
    except ValueError:  # 4300자리를 넘는 숫자 문자열
        raise blocked from None
    if sn not in scope.allowed_join_sns:
        raise blocked
    return sn


def _ordered_unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _metrics(ir: QueryIR) -> list[MetricDef]:
    ids = _ordered_unique(ir.metrics)
    if not ids:
        raise _retry("지표가 없는 조회(목록 조회)는 아직 지원하지 않습니다.")
    defs = []
    for mid in ids:
        if mid not in METRICS:
            raise _retry(f"알 수 없는 지표입니다: {mid}")
        defs.append(METRICS[mid])
    if len({m.table for m in defs}) != 1:
        raise _retry("기준 테이블이 다른 지표는 한 번에 조회할 수 없습니다.")
    if len({m.extra_where for m in defs}) != 1:
        raise _retry("고정 조건이 다른 지표는 한 번에 조회할 수 없습니다.")
    return defs


def _group_keys(ir: QueryIR, family: str, table: str) -> list[DimensionDef]:
    keys = []
    for did in _ordered_unique([*ir.group_by, *ir.dimensions]):
        if did not in DIMENSIONS:
            raise _retry(f"알 수 없는 차원입니다: {did}")
        d = DIMENSIONS[did]
        if d.family == "payment" and family != "payment":
            raise _retry(f"이 지표에는 쓸 수 없는 차원입니다: {did}")
        if d.table is not None and d.table != table:
            raise _retry(f"이 차원은 지급심사 기준 지표에서만 쓸 수 있습니다: {did}")
        keys.append(d)
    return keys


def _accident_where(role: str | None, subject: int, period: tuple[str, str] | None):
    """사고 집합(pt_accd 행)을 거르는 조건. 값은 params 로."""
    person = _PERSON.format(a="a")
    victim = f"(a.accd_sn, a.req_sn) IN ({_VICTIM_SUB})"
    if role == "insured":
        sql, params = person, [subject]
    elif role == "victim":
        sql, params = victim, [subject]
    else:
        sql, params = f"(({person}) OR {victim})", [subject, subject]
    if period:
        sql += " AND a.accd_dt BETWEEN %s AND %s"
        params += list(period)
    return sql, params


def compile_ir(ir: QueryIR, scope: Scope) -> CompiledQuery:
    subject = _target(ir, scope)  # 권한 범위가 가장 먼저
    metrics = _metrics(ir)
    family = metrics[0].family
    keys = _group_keys(ir, family, metrics[0].table)
    if ir.period is None:
        raise CompileError(
            EngineStatus.CLARIFY,
            CLARIFY_NO_DATE_TYPE,
            "기간을 어떤 날짜 기준으로 볼지 알 수 없습니다.",
        )
    date_type = ir.period.date_type
    if date_type not in PERIOD_RULES:
        raise _retry(f"지원하지 않는 기간 기준입니다: {date_type}")
    if date_type == "payment_month" and family != "payment":
        raise _retry("지급월 기간은 지급 계열 지표에서만 쓸 수 있습니다.")
    months = (ir.period.start.replace("-", ""), ir.period.end.replace("-", ""))

    rules = [PERIOD_RULES[date_type], "대상 가명번호와 개인(join_sn_typ=1)을 함께 확인한다"]
    rules.append(
        {
            "insured": "역할: 피보험자로 청구한 사고",
            "victim": "역할: 피해자로 등장한 사고",
            None: "역할 지정 없음: 피보험자 또는 피해자로 등장한 사고 전부",
        }[ir.role]
    )
    for m in metrics:
        rules.extend(r for r in m.rules if r not in rules)
    for d in keys:
        rules.extend(r for r in d.rules if r not in rules)
    if keys:
        rules.append("그룹 결과는 그룹 키 오름차순으로 고정한다")

    acc_period = months if date_type == "accident_month" else None
    where, wparams = _accident_where(ir.role, subject, acc_period)
    tables = {ACCD, metrics[0].table}
    if ir.role != "insured":
        tables.add(VCTM)

    select_keys: list[str] = []
    group_exprs: list[str] = []
    key_cols: list[str] = []
    needs_join = False
    for d in keys:
        key_cols.append(d.id)
        if d.family == family:
            expr = f"{'a' if family == 'accident' else 'p'}.{d.column}"
        else:  # 지급 지표를 사고월로 묶을 때: 사고 집합(유일한 행)과 붙인다
            expr = f"s.{d.column}"
            needs_join = True
        select_keys.append(f"{expr} AS {d.id}")
        group_exprs.append(expr)

    base = metrics[0]
    select = ", ".join(select_keys + [f"{m.expr} AS {m.id}" for m in metrics])
    params: list = []
    if family == "accident":
        sql = f"SELECT {select} FROM {ACCD} a WHERE {where}"
        params += wparams
    else:
        if needs_join:
            sql = (
                f"SELECT {select} FROM {base.table} p JOIN (SELECT a.accd_sn, a.req_sn, a.accd_dt "
                f"FROM {ACCD} a WHERE {where}) s ON s.accd_sn = p.accd_sn AND s.req_sn = p.req_sn"
            )
        else:
            sql = (
                f"SELECT {select} FROM {base.table} p WHERE (p.accd_sn, p.req_sn) IN ("
                f"SELECT a.accd_sn, a.req_sn FROM {ACCD} a WHERE {where})"
            )
        params += wparams
        conds = []
        if base.extra_where:
            conds.append(base.extra_where)
        if date_type == "payment_month":
            conds.append("p.pmnt_dt BETWEEN %s AND %s")
            params += list(months)
        if conds:
            sql += (" AND " if not needs_join else " WHERE ") + " AND ".join(conds)
    if group_exprs:
        g = ", ".join(group_exprs)
        sql += f" GROUP BY {g} ORDER BY {g}"
    else:
        # 조건에 맞는 행이 0개이면 DB 가 0줄을 돌려준다 (합계 0·NULL 과 구분하려는 것)
        sql += " HAVING COUNT(*) > 0"

    return CompiledQuery(
        sql=sql,
        params=tuple(params),
        columns=key_cols + [m.id for m in metrics],
        applied_rules=rules,
        tables=frozenset(tables),
    )
