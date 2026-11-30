"""관리자 / 읽기 전용 계정 권한 분리 검증."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql

pytestmark = pytest.mark.db

# 권한 오류(42501) 또는 read-only 트랜잭션 오류(25006)
DENIED = (psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction)


@pytest.fixture
def admin_table(admin_conn: psycopg.Connection) -> Iterator[str]:
    """관리자가 (읽기 전용 계정 생성 이후에) 새로 만든 테이블. 끝나면 정리한다."""
    name = f"t02_roles_{uuid.uuid4().hex[:8]}"
    ident = sql.Identifier(name)
    admin_conn.execute(sql.SQL("CREATE TABLE {} (id int PRIMARY KEY, v text)").format(ident))
    admin_conn.execute(sql.SQL("INSERT INTO {} VALUES (1, 'a'), (2, 'b')").format(ident))
    yield name
    admin_conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(ident))


def test_admin_can_create_and_insert(admin_conn: psycopg.Connection, admin_table: str) -> None:
    ident = sql.Identifier(admin_table)
    admin_conn.execute(sql.SQL("INSERT INTO {} VALUES (3, 'c')").format(ident))
    count = admin_conn.execute(sql.SQL("SELECT count(*) FROM {}").format(ident)).fetchone()
    assert count == (3,)


def test_reader_can_select_table_created_later(
    reader_conn: psycopg.Connection, admin_table: str
) -> None:
    rows = reader_conn.execute(
        sql.SQL("SELECT id, v FROM {} ORDER BY id").format(sql.Identifier(admin_table))
    ).fetchall()
    assert rows == [(1, "a"), (2, "b")]


def test_reader_session_defaults(reader_conn: psycopg.Connection) -> None:
    assert reader_conn.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
    assert reader_conn.execute("SHOW statement_timeout").fetchone() == ("30s",)


WRITE_STATEMENTS = {
    "insert": "INSERT INTO {t} VALUES (99, 'x')",
    "update": "UPDATE {t} SET v = 'x'",
    "delete": "DELETE FROM {t}",
    "create_table": "CREATE TABLE {new} (id int)",
    "drop": "DROP TABLE {t}",
    "truncate": "TRUNCATE {t}",
    # read-only 트랜잭션에서도 허용되는 임시 테이블은 TEMP 권한으로 막는다.
    "create_temp_table": "CREATE TEMP TABLE {new} (id int)",
    "create_schema": "CREATE SCHEMA {new}",
    "large_object": "SELECT lo_create(0)",
}


def _render(template: str, table: str) -> sql.Composed:
    return sql.SQL(template).format(
        t=sql.Identifier(table), new=sql.Identifier(f"{table}_reader_new")
    )


@pytest.mark.parametrize("kind", list(WRITE_STATEMENTS))
def test_reader_cannot_write(reader_conn: psycopg.Connection, admin_table: str, kind: str) -> None:
    with pytest.raises(DENIED):
        reader_conn.execute(_render(WRITE_STATEMENTS[kind], admin_table))


@pytest.mark.parametrize("kind", list(WRITE_STATEMENTS))
def test_reader_cannot_write_even_with_read_only_off(
    reader_conn: psycopg.Connection, admin_table: str, kind: str
) -> None:
    reader_conn.execute("SET default_transaction_read_only = off")
    assert reader_conn.execute("SHOW transaction_read_only").fetchone() == ("off",)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        reader_conn.execute(_render(WRITE_STATEMENTS[kind], admin_table))


def test_admin_table_untouched_after_reader_attempts(
    admin_conn: psycopg.Connection, reader_conn: psycopg.Connection, admin_table: str
) -> None:
    reader_conn.execute("SET default_transaction_read_only = off")
    for template in WRITE_STATEMENTS.values():
        with pytest.raises(DENIED):
            reader_conn.execute(_render(template, admin_table))
    rows = admin_conn.execute(
        sql.SQL("SELECT id, v FROM {} ORDER BY id").format(sql.Identifier(admin_table))
    ).fetchall()
    assert rows == [(1, "a"), (2, "b")]
