"""읽기 전용 실행기 (D04).

읽기 전용 계정이 자기 role 기본값을 바꿀 수 있으므로, 쿼리마다 READ ONLY 트랜잭션과
statement_timeout 을 여기서 코드로 강제한다. 결과 행은 max_rows 까지만 담는다.
오류 메시지에는 원래 예외의 내용(SQL·값)을 넣지 않는다.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg

from nl2sql_core.config import get_settings
from nl2sql_core.engine.catalog import ACCD, PMNT, PMNTDTL
from nl2sql_core.engine.errors import (
    ENGINE_DB_ERROR,
    ENGINE_DB_UNAVAILABLE,
    EngineError,
    ExecutionTimeout,
)

# 데이터 기간을 읽어도 되는 (테이블, 컬럼). 식별자는 이 목록에서만 SQL 에 들어간다.
RANGE_COLUMNS = frozenset({(ACCD, "accd_dt"), (PMNT, "pmnt_dt"), (PMNTDTL, "pmnt_dt")})


@dataclass(frozen=True)
class QueryOutput:
    columns: list[str]
    rows: list[tuple]
    truncated: bool = False


class Executor(Protocol):
    def execute(self, sql: str, params: Sequence[Any]) -> QueryOutput: ...

    def data_range(self, table: str, column: str) -> tuple[str, str] | None: ...


class PostgresExecutor:
    """PostgreSQL 실행기. connect 를 넘기면 접속 방식을 바꿀 수 있다 (연결은 쓰고 닫는다)."""

    def __init__(
        self,
        connect: Callable[[], psycopg.Connection] | None = None,
        *,
        timeout_seconds: float | None = None,
        max_rows: int | None = None,
    ) -> None:
        settings = None
        if connect is None or timeout_seconds is None or max_rows is None:
            settings = get_settings()
        if connect is None:
            dsn = settings.readonly_dsn()
            connect = lambda: psycopg.connect(dsn)  # noqa: E731
        self._connect = connect
        self.timeout_ms = int((timeout_seconds or settings.query_timeout_seconds) * 1000)
        self.max_rows = max_rows or settings.query_max_rows
        self._ranges: dict[tuple[str, str], tuple[str, str] | None] = {}

    def _run(self, sql: str, params: Sequence[Any], limit: int | None):
        try:
            conn = self._connect()
        except psycopg.Error:
            raise EngineError(ENGINE_DB_UNAVAILABLE, "DB에 접속하지 못했습니다.") from None
        try:
            with conn:  # 끝나면 롤백 (읽기만 하므로 커밋할 것이 없다)
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute(f"SET LOCAL statement_timeout = {int(self.timeout_ms)}")
                cur = conn.execute(sql, list(params))
                columns = [d.name for d in cur.description or []]
                if limit is None:
                    rows = cur.fetchall()
                else:
                    rows = cur.fetchmany(limit + 1)
                conn.rollback()
                return columns, rows
        except psycopg.errors.QueryCanceled:
            raise ExecutionTimeout("조회 시간이 제한을 넘었습니다.") from None
        except psycopg.OperationalError:
            raise EngineError(ENGINE_DB_UNAVAILABLE, "DB 연결이 끊겼거나 쓸 수 없습니다.") from None
        except psycopg.Error:
            raise EngineError(ENGINE_DB_ERROR, "DB 조회 중 오류가 났습니다.") from None
        finally:
            conn.close()

    def execute(self, sql: str, params: Sequence[Any]) -> QueryOutput:
        columns, rows = self._run(sql, params, self.max_rows)
        truncated = len(rows) > self.max_rows
        return QueryOutput(columns, [tuple(r) for r in rows[: self.max_rows]], truncated)

    def data_range(self, table: str, column: str) -> tuple[str, str] | None:
        if (table, column) not in RANGE_COLUMNS:
            raise EngineError(ENGINE_DB_ERROR, "데이터 기간을 읽을 수 없는 컬럼입니다.")
        key = (table, column)
        if key not in self._ranges:
            _, rows = self._run(f"SELECT MIN({column}), MAX({column}) FROM {table}", [], None)
            lo, hi = rows[0] if rows else (None, None)
            self._ranges[key] = (lo, hi) if lo is not None and hi is not None else None
        return self._ranges[key]
