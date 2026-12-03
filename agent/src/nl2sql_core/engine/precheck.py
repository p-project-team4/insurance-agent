"""실행 전 검사. 컴파일된 SQL 이 읽기 전용 단일 조회이고 권한 범위 안인지 확인한다 (DB 불필요).

검사 결과는 EngineResult.validation 에 {"check", "result"} 로 남긴다. 값은 담지 않는다.
"""

from __future__ import annotations

import re

from nl2sql_core.contracts import Scope
from nl2sql_core.engine.catalog import ACCD, PMNT, PMNTDTL, VCTM
from nl2sql_core.engine.compiler import CompiledQuery

ALLOWED_TABLES = frozenset({ACCD, VCTM, PMNT, PMNTDTL})
PASS = "통과"
FAIL = "실패"

_TABLE_TOKEN = re.compile(r"\bsdb1_\w+")
_TARGET_COND = re.compile(r"\bjoin_sn = %s\b")


def _single_select(q: CompiledQuery, scope: Scope) -> bool:
    return q.sql.lstrip().upper().startswith("SELECT") and ";" not in q.sql


def _tables_allowed(q: CompiledQuery, scope: Scope) -> bool:
    used = set(q.tables) | set(_TABLE_TOKEN.findall(q.sql))
    return bool(q.tables) and used <= ALLOWED_TABLES


def _placeholders_match(q: CompiledQuery, scope: Scope) -> bool:
    return q.sql.count("%s") == len(q.params)


def _target_in_scope(q: CompiledQuery, scope: Scope) -> bool:
    if not _TARGET_COND.search(q.sql):
        return False
    ints = [p for p in q.params if isinstance(p, int) and not isinstance(p, bool)]
    return bool(ints) and all(p in scope.allowed_join_sns for p in ints)


CHECKS = (
    ("읽기 전용 단일 SELECT", _single_select),
    ("허용된 테이블만 사용", _tables_allowed),
    ("자리표시와 값 개수 일치", _placeholders_match),
    ("대상자 조건과 권한 범위", _target_in_scope),
)


def precheck(q: CompiledQuery, scope: Scope) -> tuple[bool, list[dict[str, str]]]:
    """(모두 통과했는가, validation 목록). 검사 중 예외가 나면 그 항목은 실패로 본다."""
    results = []
    for name, fn in CHECKS:
        try:
            ok = fn(q, scope)
        except Exception:
            ok = False
        results.append({"check": name, "result": PASS if ok else FAIL})
    return all(r["result"] == PASS for r in results), results
