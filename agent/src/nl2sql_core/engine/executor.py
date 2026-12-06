"""읽기 전용 실행기 (D04).

읽기 전용 계정이 자기 role 기본값을 바꿀 수 있으므로, 쿼리마다 READ ONLY 트랜잭션과
statement_timeout 을 여기서 코드로 강제한다. 결과 행은 max_rows 까지만 담는다.
오류 메시지에는 원래 예외의 내용(SQL·값)을 넣지 않는다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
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


class ExecutorSession(Protocol):
    """한 트랜잭션 안에서 기간 확인과 본 조회를 같은 스냅샷으로 한다."""

    def data_range(self, table: str, column: str) -> tuple[str, str] | None: ...

    def execute(self, sql: str, params: Sequence[Any]) -> QueryOutput: ...


class Executor(Protocol):
    def session(self) -> AbstractContextManager[ExecutorSession]:
        """질문 하나를 위한 연결·트랜잭션. 빠져나올 때 항상 롤백하고 연결을 닫는다."""
        ...


def _translate(exc: psycopg.Error) -> Exception:
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return ExecutionTimeout("조회 시간이 제한을 넘었습니다.")
    if isinstance(exc, psycopg.OperationalError):
        return EngineError(ENGINE_DB_UNAVAILABLE, "DB 연결이 끊겼거나 쓸 수 없습니다.")
    return EngineError(ENGINE_DB_ERROR, "DB 조회 중 오류가 났습니다.")


class _PgSession:
    def __init__(self, conn: psycopg.Connection, max_rows: int) -> None:
        self._conn = conn
        self._max_rows = max_rows

    def _fetch(self, sql: str, params: Sequence[Any], limit: int | None):
        try:
            if limit is None:
                cur = self._conn.execute(sql, list(params))
                return [d.name for d in cur.description or []], cur.fetchall()
            # 서버 측 커서: 상한(+1)만큼만 받아 온다. 시간 초과는 실행·가져오기 어디서든 난다.
            with self._conn.cursor(name="nl2sql_exec") as cur:
                cur.execute(sql, list(params))
                columns = [d.name for d in cur.description or []]
                return columns, cur.fetchmany(limit + 1)
        except psycopg.Error as exc:
            raise _translate(exc) from None

    def execute(self, sql: str, params: Sequence[Any]) -> QueryOutput:
        columns, rows = self._fetch(sql, params, self._max_rows)
        truncated = len(rows) > self._max_rows
        return QueryOutput(columns, [tuple(r) for r in rows[: self._max_rows]], truncated)

    def data_range(self, table: str, column: str) -> tuple[str, str] | None:
        if (table, column) not in RANGE_COLUMNS:
            raise EngineError(ENGINE_DB_ERROR, "데이터 기간을 읽을 수 없는 컬럼입니다.")
        # 컬럼을 함수로 감싸지 않아야 B-tree 색인을 탄다.
        _, rows = self._fetch(f"SELECT MIN({column}), MAX({column}) FROM {table}", [], None)
        lo, hi = rows[0] if rows else (None, None)
        return (lo, hi) if lo is not None and hi is not None else None


class PostgresExecutor:
    """PostgreSQL 실행기. connect 를 넘기면 접속 방식을 바꿀 수 있다 (연결은 쓰고 닫는다).

    기간을 기억(캐시)하지 않는다. 질문마다 session() 안에서 기간을 읽고 본 조회를 한다.

    connect_timeout_seconds 는 connect 를 직접 넘기면 쓰이지 않는다 (넘긴 connect 가 알아서 정한다).
    psycopg 는 2초 미만 값을 2초로 올린다.
    """

    def __init__(
        self,
        connect: Callable[[], psycopg.Connection] | None = None,
        *,
        timeout_seconds: float | None = None,
        max_rows: int | None = None,
        connect_timeout_seconds: int | None = None,
    ) -> None:
        if connect_timeout_seconds is not None and connect_timeout_seconds <= 0:
            raise ValueError("connect_timeout_seconds 는 0보다 커야 합니다")
        settings = None
        if connect is None or timeout_seconds is None or max_rows is None:
            settings = get_settings()
        if connect is None:
            dsn = settings.readonly_dsn()
            ct = (
                connect_timeout_seconds
                if connect_timeout_seconds is not None
                else settings.db_connect_timeout_seconds
            )
            # 접속 대기 제한: DB가 응답하지 않을 때 무한정 기다리지 않는다
            connect = lambda: psycopg.connect(dsn, connect_timeout=ct)  # noqa: E731
        self._connect = connect
        self.timeout_ms = int((timeout_seconds or settings.query_timeout_seconds) * 1000)
        self.max_rows = max_rows or settings.query_max_rows

    @contextmanager
    def session(self) -> Iterator[_PgSession]:
        try:
            conn = self._connect()
        except psycopg.Error:
            raise EngineError(ENGINE_DB_UNAVAILABLE, "DB에 접속하지 못했습니다.") from None
        try:
            # 주입된 연결이 autocommit 이면 READ ONLY·SET LOCAL 이 듣지 않으니 항상 끈다.
            conn.autocommit = False
            try:
                # REPEATABLE READ: 기간 확인과 본 조회가 같은 스냅샷을 본다.
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                conn.execute(f"SET LOCAL statement_timeout = {int(self.timeout_ms)}")
            except psycopg.Error as exc:
                raise _translate(exc) from None
            yield _PgSession(conn, self.max_rows)
        finally:
            try:
                conn.rollback()  # 읽기만 하므로 커밋할 것이 없다
            except psycopg.Error:
                pass
            conn.close()

    def execute(self, sql: str, params: Sequence[Any]) -> QueryOutput:
        """한 번짜리 조회 (자체 트랜잭션)."""
        with self.session() as s:
            return s.execute(sql, params)

    def data_range(self, table: str, column: str) -> tuple[str, str] | None:
        with self.session() as s:
            return s.data_range(table, column)
