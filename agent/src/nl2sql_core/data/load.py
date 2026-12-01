"""전처리한 CSV 10개(+ manifest.json)를 PostgreSQL 10개 테이블에 한 트랜잭션으로 적재한다.

    python -m nl2sql_core.data.load [--processed agent/data/processed] [--replace]

`load(conn, processed_dir, replace=False)`:

1. 적재 전 파일 검사: 폴더와 파일이 일반 폴더/파일(심볼릭 링크 아님)이고 파일 집합이 정확히
   `OUTPUT_FILE_NAMES`와 같다. manifest 를 읽고, 결과 파일마다 한 번만 열어 그 핸들로 SHA-256,
   헤더, 행 수를 manifest·schema.TABLES 와 맞춘다. 같은 핸들을 되감아 COPY 하므로 검사한 파일과
   적재하는 파일이 같고, COPY 로 보낸 바이트의 SHA-256 도 다시 확인한다.
2. 한 트랜잭션(전부 성공해야 커밋): 테이블 구조 확인, ACCESS EXCLUSIVE 잠금, 빈 테이블 확인
   (replace 면 TRUNCATE, CASCADE 없음), 부모 -> 자식 순서 COPY, 행 수·row_id·금액 합계·NULL 건수·
   유효기간 범위·고아 행 SQL 집계 확인, 내용 확인(COPY TO 로 받은 바이트의 SHA-256 이 파일과 같음).
3. 커밋 뒤 ANALYZE. 실패해도 적재는 유지되고 값 없는 경고만 남긴다.

세션 설정(lock_timeout, log_*)은 `set_config(..., true)`(SET LOCAL)로만 바꾸므로 트랜잭션이 끝나면
원래대로다. 권한·역할·스키마·DDL·autocommit 은 바꾸지 않는다.
호출자가 이미 트랜잭션 안이면 거부한다.

**값이 새지 않게:** psycopg/PostgreSQL 오류의 메시지·DETAIL·CONTEXT 에는 데이터 값이 들어갈 수 있다.
그래서 원래 예외는 str() 로 쓰지 않고 연결하지도 않는다. 단계, 테이블명, SQLSTATE, 알려진
제약·컬럼 이름, CONTEXT 의 줄 번호(숫자)만 뽑아 except 블록 밖에서 새 `LoadError` 를 만든다
(`__cause__`/`__context__` 모두 None). 서버 로그에는 COPY 오류의 CONTEXT 가 남을 수 있어서
트랜잭션 안에서만 log_min_messages=panic, log_min_error_statement=panic,
log_error_verbosity=terse 로 바꾼다 (관리자 권한 필요, 못 바꾸면 안전한 오류로 멈춘다).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import logging
import os
import re
import stat
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

from nl2sql_core.data.preprocess import (
    AMOUNT_COLUMNS,
    DEFAULT_OUT_DIR,
    OUTPUT_FILE_NAMES,
    Manifest,
    PreprocessError,
    read_manifest,
)
from nl2sql_core.data.schema import TABLES, TABLES_BY_NAME, Table

logger = logging.getLogger(__name__)

LOCK_TIMEOUT_MS = 10_000  # 다른 연결이 테이블을 잡고 있을 때 기다리는 시간 (테스트에서 줄인다)
_CHUNK = 1 << 20
_COPY_OPTIONS = "(FORMAT csv, HEADER true, DELIMITER ',', NULL '', ENCODING 'UTF8')"
_SAFE_SESSION_SETTINGS = (
    ("log_min_messages", "panic"),
    ("log_min_error_statement", "panic"),
    ("log_error_verbosity", "terse"),
)
_SQLSTATE_RE = re.compile(r"[0-9A-Z]{5}")
_COPY_LINE_RE = re.compile(r"COPY [a-z0-9_]+, line ([0-9]{1,12})")
_KNOWN_TABLES = frozenset(TABLES_BY_NAME)


class LoadError(Exception):
    """적재하지 못했다. 메시지에는 데이터 값, 접속 정보, 원래 예외의 문구가 들어가지 않는다."""


class _Fail(Exception):
    """내부용: 안전한 메시지를 가진 실패. load() 가 except 블록 밖에서 LoadError 로 바꾼다."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass
class _Context:
    stage: str = "start"
    table: str | None = None


@dataclass
class _Source:
    table: Table
    handle: BinaryIO
    sha256: str
    rows: int


# ---------------------------------------------------------------- 안전한 오류 설명


def _describe(exc: BaseException, ctx: _Context) -> str:
    """예외에서 값이 없는 정보만 뽑는다 (str(exc) 를 쓰지 않는다)."""
    parts = [f"stage={ctx.stage}"]
    if ctx.table in _KNOWN_TABLES:
        parts.append(f"table={ctx.table}")
    parts.append(f"error={type(exc).__name__}")
    if isinstance(exc, psycopg.Error):
        state = exc.sqlstate
        if isinstance(state, str) and _SQLSTATE_RE.fullmatch(state):
            parts.append(f"sqlstate={state}")
        diag = exc.diag
        constraint = diag.constraint_name
        if (
            isinstance(constraint, str)
            and re.fullmatch(r"[a-z0-9_]{1,63}", constraint)
            and any(constraint.startswith(t) for t in _KNOWN_TABLES)
        ):
            parts.append(f"constraint={constraint}")
        known = TABLES_BY_NAME.get(ctx.table or "")
        column = diag.column_name
        if known is not None and isinstance(column, str) and column in known.db_column_names:
            parts.append(f"column={column}")
        context = diag.context
        if isinstance(context, str):
            match = _COPY_LINE_RE.match(context)
            if match:
                parts.append(f"file_line={match.group(1)}")
    return "load failed: " + " ".join(parts)


# ---------------------------------------------------------------- 파일 검사


def _hash_file(handle: BinaryIO) -> tuple[str, int, bytes, bool]:
    """파일 전체의 SHA-256, 줄 수, 첫 줄(헤더, 개행 제외), 마지막이 개행인지. 처음으로 되감는다."""
    digest = hashlib.sha256()
    newlines = 0
    last = b"\n"
    while chunk := handle.read(_CHUNK):
        digest.update(chunk)
        newlines += chunk.count(b"\n")
        last = chunk[-1:]
    handle.seek(0)
    header = handle.readline(1 << 16).rstrip(b"\n")
    handle.seek(0)
    return digest.hexdigest(), newlines, header, last == b"\n"


def _open_sources(
    stack: contextlib.ExitStack, directory: Path, manifest: Manifest
) -> list[_Source]:
    sources: list[_Source] = []
    for table in TABLES:
        path = directory / table.csv_file
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise _Fail(f"file check failed: {table.csv_file} cannot be opened") from None
        handle = os.fdopen(fd, "rb", buffering=0)  # 버퍼 없이: 되감으면 항상 파일을 다시 읽는다
        stack.enter_context(handle)
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise _Fail(f"file check failed: {table.csv_file} is not a regular file")
        info = manifest.output_files[table.csv_file]
        sha, newlines, header, ends_with_newline = _hash_file(handle)
        if sha != info.sha256:
            raise _Fail(f"file check failed: {table.csv_file} sha256 differs from manifest")
        if header != ",".join(table.db_column_names).encode("ascii"):
            raise _Fail(f"file check failed: {table.csv_file} header differs from schema")
        if not ends_with_newline or newlines - 1 != info.rows:
            raise _Fail(f"file check failed: {table.csv_file} row count differs from manifest")
        sources.append(_Source(table, handle, sha, info.rows))
    return sources


def _check_folder(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise _Fail("file check failed: processed folder is not a regular directory")
    names = set(os.listdir(directory))
    missing = sorted(OUTPUT_FILE_NAMES - names)
    extra = len(names - OUTPUT_FILE_NAMES)
    if missing or extra:
        detail = f"missing={','.join(missing) or '-'} unexpected_count={extra}"
        raise _Fail(f"file check failed: file set differs ({detail})")
    for name in sorted(names):
        mode = os.lstat(directory / name).st_mode
        if not stat.S_ISREG(mode):
            raise _Fail(f"file check failed: {name} is not a regular file")


# ---------------------------------------------------------------- DB 검사


def _qualified(schema: str, name: str) -> sql.Identifier:
    return sql.Identifier(schema, name)


def _expected_type(column) -> str:  # noqa: ANN001
    if column.kind == "bigint":
        return "bigint"
    if column.kind == "ym_flag":
        return "smallint"
    return f"character varying({column.max_length})"


def _check_structure(cur: psycopg.Cursor, ctx: _Context) -> None:
    ctx.stage = "structure"
    rows = cur.execute(
        "SELECT c.relname, c.relkind, c.relhassubclass, c.relispartition, "
        "a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attgenerated, "
        "a.attidentity "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
        "WHERE n.nspname = current_schema() AND c.relname = ANY(%s) "
        "ORDER BY c.relname, a.attnum",
        [sorted(_KNOWN_TABLES)],
    ).fetchall()
    found: dict[str, dict] = {}
    for relname, relkind, hassub, ispart, attname, atttype, notnull, gen, ident in rows:
        entry = found.setdefault(relname, {"kind": (relkind, hassub, ispart), "columns": []})
        if attname is not None:
            entry["columns"].append((attname, atttype, not notnull, gen, ident))
    for table in TABLES:
        entry = found.get(table.name)
        if entry is None:
            raise _Fail(f"structure check failed: table {table.name} does not exist")
        if entry["kind"] != ("r", False, False):
            raise _Fail(
                f"structure check failed: table {table.name} is not a plain table "
                "(view, partition, or has inheritance children)"
            )
        want = [(c.db_name, _expected_type(c), c.nullable, "", "") for c in table.columns]
        if entry["columns"] != want:
            raise _Fail(f"structure check failed: table {table.name} columns differ from schema")


def _lock_and_check_empty(
    cur: psycopg.Cursor, schema: str, ctx: _Context, *, replace: bool
) -> None:
    ctx.stage = "lock"
    names = sql.SQL(", ").join(_qualified(schema, t.name) for t in TABLES)
    cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(names))
    _check_structure(cur, ctx)  # 잠근 뒤에 한 번 더: 그 사이 바뀌지 않았음을 확인
    ctx.stage = "empty-check"
    nonempty = []
    for table in TABLES:
        ctx.table = table.name
        row = cur.execute(
            sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(_qualified(schema, table.name))
        ).fetchone()
        if row[0]:
            nonempty.append(table.name)
    ctx.table = None
    if nonempty and not replace:
        raise _Fail(
            f"tables already contain data ({len(nonempty)} of {len(TABLES)}); "
            "nothing was changed. Use replace to overwrite"
        )
    if replace:
        ctx.stage = "truncate"
        cur.execute(sql.SQL("TRUNCATE TABLE ONLY {}").format(names))


def _copy_table(cur: psycopg.Cursor, schema: str, source: _Source, ctx: _Context) -> int:
    ctx.stage = "copy"
    ctx.table = source.table.name
    table = source.table
    stmt = sql.SQL("COPY {} ({}) FROM STDIN " + _COPY_OPTIONS).format(
        _qualified(schema, table.name),
        sql.SQL(", ").join(sql.Identifier(c) for c in table.db_column_names),
    )
    source.handle.seek(0)
    digest = hashlib.sha256()
    with cur.copy(stmt) as copy:
        while chunk := source.handle.read(_CHUNK):
            digest.update(chunk)
            copy.write(chunk)
    copied = cur.rowcount
    if digest.hexdigest() != source.sha256:
        raise _Fail(f"file check failed: {table.csv_file} changed during load (sha256 differs)")
    return copied


def _check_aggregates(
    cur: psycopg.Cursor, schema: str, manifest: Manifest, ctx: _Context
) -> dict[str, int]:
    ctx.stage = "verify"
    counts: dict[str, int] = {}
    amounts_by_table: dict[str, list[str]] = {}
    for tname, col in AMOUNT_COLUMNS:
        amounts_by_table.setdefault(tname, []).append(col.lower())
    for table in TABLES:
        ctx.table = table.name
        expected_rows = manifest.output_files[table.csv_file].rows
        qtable = _qualified(schema, table.name)
        if table.parent is None:
            amount_cols = amounts_by_table.get(table.name, [])
            null_cols = sorted(
                key.split(".", 1)[1]
                for key in manifest.null_conversions
                if key.split(".", 1)[0] == table.name
            )
            exprs = [
                sql.SQL("count(*)"),
                sql.SQL("count(DISTINCT row_id)"),
                sql.SQL("min(row_id)"),
                sql.SQL("max(row_id)"),
            ]
            exprs += [
                sql.SQL("coalesce(sum({}), 0)").format(sql.Identifier(c)) for c in amount_cols
            ]
            exprs += [
                sql.SQL("count(*) FILTER (WHERE {} IS NULL)").format(sql.Identifier(c))
                for c in null_cols
            ]
            row = cur.execute(
                sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(exprs), qtable)
            ).fetchone()
            count, distinct, lo, hi = row[:4]
            counts[table.name] = count
            if count != expected_rows:
                raise _Fail(f"verify failed: {table.name} row count differs from manifest")
            if distinct != count or (count > 0 and (lo != 1 or hi != count)):
                raise _Fail(f"verify failed: {table.name} row_id is not 1..N without gaps")
            sums = row[4 : 4 + len(amount_cols)]
            for col, value in zip(amount_cols, sums, strict=True):
                if int(value) != manifest.amount_sums[f"{table.name}.{col}"]:
                    raise _Fail(f"verify failed: {table.name}.{col} sum differs from manifest")
            nulls = row[4 + len(amount_cols) :]
            for col, value in zip(null_cols, nulls, strict=True):
                if value != manifest.null_conversions[f"{table.name}.{col}"]:
                    raise _Fail(
                        f"verify failed: {table.name}.{col} NULL count differs from manifest"
                    )
        else:
            row = cur.execute(
                sql.SQL(
                    "SELECT count(*), min(valid_start_ym), max(valid_end_ym), "
                    "count(*) FILTER (WHERE NOT EXISTS "
                    "(SELECT 1 FROM {parent} p WHERE p.row_id = v.row_id)) FROM {t} v"
                ).format(parent=_qualified(schema, table.parent), t=qtable)
            ).fetchone()
            count, first, last, orphans = row
            counts[table.name] = count
            if count != expected_rows:
                raise _Fail(f"verify failed: {table.name} row count differs from manifest")
            span = manifest.valid_periods[table.name]
            if (first, last) != (span.first_ym, span.last_ym):
                raise _Fail(f"verify failed: {table.name} period range differs from manifest")
            if orphans:
                raise _Fail(f"verify failed: {table.name} has rows without a parent row")
    ctx.table = None
    return counts


def _check_content(cur: psycopg.Cursor, schema: str, sources: list[_Source], ctx: _Context) -> None:
    ctx.stage = "content-check"
    for source in sources:
        table = source.table
        ctx.table = table.name
        order = ["row_id"] + (["valid_start_ym"] if table.parent else [])
        stmt = sql.SQL("COPY (SELECT {} FROM {} ORDER BY {}) TO STDOUT " + _COPY_OPTIONS).format(
            sql.SQL(", ").join(sql.Identifier(c) for c in table.db_column_names),
            _qualified(schema, table.name),
            sql.SQL(", ").join(sql.Identifier(c) for c in order),
        )
        digest = hashlib.sha256()
        with cur.copy(stmt) as copy:
            for data in copy:
                digest.update(data)
        if digest.hexdigest() != source.sha256:
            raise _Fail(f"content check failed: {table.name} differs from file {table.csv_file}")
    ctx.table = None


# ---------------------------------------------------------------- 본체


def _run(conn: psycopg.Connection, directory: Path, replace: bool, ctx: _Context) -> dict[str, int]:
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise _Fail("connection is already in a transaction; commit or roll back first")
    ctx.stage = "file-check"
    _check_folder(directory)
    try:
        manifest = read_manifest(directory)
    except PreprocessError as exc:
        raise _Fail(f"file check failed: {exc}") from None
    with contextlib.ExitStack() as stack:
        sources = _open_sources(stack, directory, manifest)
        with conn.transaction():
            ctx.stage = "session-settings"
            cur = conn.cursor()
            cur.execute("SELECT set_config('lock_timeout', %s, true)", [f"{LOCK_TIMEOUT_MS}ms"])
            for name, value in _SAFE_SESSION_SETTINGS:
                cur.execute("SELECT set_config(%s, %s, true)", [name, value])
            ctx.stage = "schema"
            schema = cur.execute("SELECT current_schema()").fetchone()[0]
            if schema is None:
                raise _Fail("no usable schema in search_path")
            _check_structure(cur, ctx)
            _lock_and_check_empty(cur, schema, ctx, replace=replace)
            for source in sources:  # TABLES 순서: 부모가 유효기간 테이블보다 먼저
                copied = _copy_table(cur, schema, source, ctx)
                if copied != source.rows:
                    raise _Fail(f"verify failed: {source.table.name} COPY row count differs")
            ctx.table = None
            counts = _check_aggregates(cur, schema, manifest, ctx)
            _check_content(cur, schema, sources, ctx)
            ctx.stage = "commit"
    _analyze(conn, schema)
    return counts


def _analysis_statement(schema: str, name: str) -> sql.Composed:
    return sql.SQL("ANALYZE {}").format(_qualified(schema, name))


def _analyze(conn: psycopg.Connection, schema: str) -> None:
    """커밋 뒤 통계 갱신. 실패해도 적재는 유지하고 값 없는 경고만 남긴다."""
    for table in TABLES:
        failure = None
        try:
            with conn.transaction():
                conn.execute(
                    "SELECT set_config('lock_timeout', %s, true)", [f"{LOCK_TIMEOUT_MS}ms"]
                )
                conn.execute(_analysis_statement(schema, table.name))
        except psycopg.Error as exc:
            failure = _describe(exc, _Context(stage="analyze", table=table.name))
        if failure is not None:
            logger.warning("%s (data was committed; only ANALYZE failed)", failure)


def load(
    conn: psycopg.Connection, processed_dir: str | Path, *, replace: bool = False
) -> dict[str, int]:
    """CSV 10개를 현재 스키마의 테이블 10개에 적재하고 테이블별 행 수를 돌려준다.

    테이블은 미리 있어야 한다(DDL 은 실행하지 않는다). 실패하면 `LoadError` 이고 DB 는 그대로다
    (replace 면 이전 데이터가 그대로 남는다).
    """
    ctx = _Context()
    message: str | None = None
    counts: dict[str, int] = {}
    try:
        counts = _run(conn, Path(processed_dir), replace, ctx)
    except _Fail as exc:
        message = exc.message
    except Exception as exc:
        message = _describe(exc, ctx)
    if message is not None:
        raise LoadError(message)  # except 블록 밖: __cause__ 와 __context__ 가 없다
    return counts


# ---------------------------------------------------------------- CLI


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m nl2sql_core.data.load",
        description="전처리 CSV 10개를 PostgreSQL 에 한 트랜잭션으로 적재한다 (관리자 계정).",
    )
    ap.add_argument(
        "--processed",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="전처리 결과 폴더 (기본: agent/data/processed)",
    )
    ap.add_argument(
        "--replace",
        action="store_true",
        help="데이터가 있어도 같은 트랜잭션에서 비우고 다시 적재한다 (실패하면 이전 그대로)",
    )
    args = ap.parse_args(argv)

    try:
        from nl2sql_core.config import get_settings

        dsn = get_settings().admin_dsn()
    except Exception:
        print("error: could not load database settings", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(dsn) as conn:
            counts = load(conn, args.processed, replace=args.replace)
    except LoadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except psycopg.Error as exc:
        print(
            f"error: database connection or execution failed ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 2
    print("테이블별 적재 행 수")
    for name, rows in counts.items():
        print(f"  {name}: {rows}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
