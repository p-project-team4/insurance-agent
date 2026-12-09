"""적재기(load) DB 통합 테스트. 고유한 임시 스키마(t06_)에서만 하고 실패해도 그 스키마만 지운다.

사례 CSV -> preprocess -> load. 기대값은 손으로 계산한 숫자를 직접 적는다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.pq import TransactionStatus
from scenarios import write_scenario_csvs

from nl2sql_core.config import get_settings
from nl2sql_core.data import load as load_mod
from nl2sql_core.data.ddl import apply_ddl
from nl2sql_core.data.load import LoadError, load
from nl2sql_core.data.preprocess import MANIFEST_NAME, preprocess
from nl2sql_core.data.schema import TABLES

pytestmark = pytest.mark.db

NAMES = [t.name for t in TABLES]
SESSION_SETTINGS = (
    "lock_timeout",
    "log_min_messages",
    "log_min_error_statement",
    "log_error_verbosity",
    "search_path",
    "statement_timeout",
    "client_min_messages",
)


@dataclass
class Env:
    schema: str
    settings: dict[str, str]
    admin: psycopg.Connection
    _open: list[psycopg.Connection]

    def conninfo(self, role: str = "ADMIN", *, search_path: bool = True) -> str:
        extra = {"options": f"-c search_path={self.schema}"} if search_path else {}
        return make_conninfo(
            host=self.settings["POSTGRES_HOST"],
            port=self.settings["POSTGRES_PORT"],
            dbname=self.settings["POSTGRES_DB"],
            user=self.settings[f"POSTGRES_{role}_USER"],
            password=self.settings[f"POSTGRES_{role}_PASSWORD"],
            connect_timeout=3,
            **extra,
        )

    def connect(self, *, autocommit: bool, role: str = "ADMIN") -> psycopg.Connection:
        conn = psycopg.connect(self.conninfo(role), autocommit=autocommit)
        self._open.append(conn)
        return conn

    def count(self, table: str) -> int:
        stmt = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(self.schema, table))
        return self.admin.execute(stmt).fetchone()[0]

    def counts(self) -> dict[str, int]:
        return {n: self.count(n) for n in NAMES}

    def assert_empty(self) -> None:
        assert self.counts() == dict.fromkeys(NAMES, 0)

    def snapshot(self) -> dict[str, tuple[int, str | None]]:
        """테이블별 (행 수, 내용 해시). 이전 데이터가 그대로인지 비교한다."""
        out = {}
        for t in TABLES:
            order = "row_id" + (", valid_start_ym" if t.parent else "")
            stmt = sql.SQL(
                "SELECT count(*), md5(string_agg(x::text, '|' ORDER BY {})) FROM {} x"
            ).format(sql.SQL(order), sql.Identifier(self.schema, t.name))
            out[t.name] = tuple(self.admin.execute(stmt).fetchone())
        return out

    def settings_of(self, conn: psycopg.Connection) -> dict[str, str]:
        return {k: conn.execute(f"SHOW {k}").fetchone()[0] for k in SESSION_SETTINGS}

    def run(self, statement: str) -> None:
        self.admin.execute(statement.replace("{s}", self.schema))


@pytest.fixture
def env(db_settings, admin_conn) -> Iterator[Env]:
    schema = f"t06_{uuid.uuid4().hex[:12]}"
    environment = Env(schema, db_settings, admin_conn, [])
    admin_conn.execute(f"CREATE SCHEMA {schema}")
    try:
        with psycopg.connect(environment.conninfo(), autocommit=True) as ddl_conn:
            apply_ddl(ddl_conn)
        yield environment
    finally:
        for conn in environment._open:
            if not conn.closed:
                with_suppress_close(conn)
        admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def with_suppress_close(conn: psycopg.Connection) -> None:
    try:
        conn.rollback()
    except psycopg.Error:
        pass
    conn.close()


@pytest.fixture(scope="module")
def base_dir(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("loadit")
    write_scenario_csvs(base / "raw")
    preprocess(base / "raw", base / "processed")
    return base / "processed"


@pytest.fixture
def processed(base_dir, tmp_path) -> Path:
    dest = tmp_path / "processed"
    shutil.copytree(base_dir, dest)
    return dest


def manifest_rows(directory: Path) -> dict[str, int]:
    m = json.loads((directory / MANIFEST_NAME).read_text())
    return {t.name: m["output_files"][t.csv_file]["rows"] for t in TABLES}


def rewrite_manifest(directory: Path, edit: Callable[[dict], None]) -> None:
    path = directory / MANIFEST_NAME
    obj = json.loads(path.read_text())
    edit(obj)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def refresh_hash(directory: Path, name: str) -> None:
    sha = hashlib.sha256((directory / name).read_bytes()).hexdigest()
    rewrite_manifest(directory, lambda m: m["output_files"][name].update(sha256=sha))


def set_field(directory: Path, table: str, row: int, column: str, value: str) -> None:
    """결과 CSV 의 데이터 row(1부터) 의 컬럼 값을 바꾸고 manifest 해시를 다시 맞춘다."""
    t = next(t for t in TABLES if t.name == table)
    idx = t.db_column_names.index(column)
    path = directory / t.csv_file
    lines = path.read_bytes().decode("ascii").split("\n")
    fields = lines[row].split(",")
    fields[idx] = value
    lines[row] = ",".join(fields)
    path.write_bytes("\n".join(lines).encode("ascii"))
    refresh_hash(directory, t.csv_file)


def other_dir(base_dir: Path, tmp_path: Path, edit: Callable[[Path], None]) -> Path:
    dest = tmp_path / "other"
    shutil.copytree(base_dir, dest)
    edit(dest)
    return dest


# ------------------------------------------------------------------ 성공


@pytest.mark.parametrize("autocommit", [True, False])
def test_load_commits_and_restores_connection_state(env, processed, autocommit):
    conn = env.connect(autocommit=autocommit)
    before = env.settings_of(conn)
    if not autocommit:
        conn.rollback()  # SHOW 로 열린 트랜잭션을 닫는다
    counts = load(conn, processed)
    assert counts == manifest_rows(processed)
    assert env.counts() == counts  # 다른 연결(admin)에서 커밋된 데이터가 보인다
    assert conn.autocommit is autocommit
    assert conn.info.transaction_status == TransactionStatus.IDLE
    assert env.settings_of(conn) == before


def test_row_counts_match_ten_tables(env, processed):
    counts = load(env.connect(autocommit=True), processed)
    assert list(counts) == NAMES and len(counts) == 10
    assert counts["sdb1_i_ct_cont"] == 26 and counts["sdb1_i_pt_vctm"] == 40


def test_failed_load_leaves_non_autocommit_connection_idle(env, processed):
    set_field(processed, "sdb1_i_ct_rlps", 1, "pol_sn", "NOTANUMBER")
    conn = env.connect(autocommit=False)
    with pytest.raises(LoadError):
        load(conn, processed)
    assert conn.info.transaction_status == TransactionStatus.IDLE
    assert conn.autocommit is False
    env.assert_empty()


def test_connection_already_in_transaction_is_refused_and_untouched(env, processed):
    env.run("CREATE TABLE {s}.caller_marker (i int)")
    conn = env.connect(autocommit=False)
    conn.execute("INSERT INTO caller_marker VALUES (1)")
    with pytest.raises(LoadError) as info:
        load(conn, processed)
    assert "already in a transaction" in str(info.value)
    assert conn.info.transaction_status == TransactionStatus.INTRANS  # 롤백·커밋하지 않았다
    assert env.admin.execute(f"SELECT count(*) FROM {env.schema}.caller_marker").fetchone()[0] == 0
    conn.commit()
    assert env.admin.execute(f"SELECT count(*) FROM {env.schema}.caller_marker").fetchone()[0] == 1
    conn.execute("INSERT INTO caller_marker VALUES (2)")
    with pytest.raises(LoadError):
        load(conn, processed)
    conn.rollback()
    assert env.admin.execute(f"SELECT count(*) FROM {env.schema}.caller_marker").fetchone()[0] == 1
    env.assert_empty()


# ------------------------------------------------------------------ 사례를 SQL 로 확인


@pytest.fixture
def loaded(env, processed) -> psycopg.Connection:
    conn = env.connect(autocommit=True)
    load(conn, processed)
    return conn


def one(conn: psycopg.Connection, query: str, *params):
    return conn.execute(query, params).fetchall()


def test_multi_payment_true_and_inflated_sum(loaded):
    # 손계산: 상세 4행 100+200+300+400 = 1000, 지급사유 3행과 2키 조인하면 4*3 = 12행, 합 3000
    assert one(loaded, "SELECT sum(pmnt_amt) FROM sdb1_i_pt_pmntdtl WHERE accd_sn = 90000101") == [
        (1000,)
    ]
    inflated = one(
        loaded,
        "SELECT count(*), sum(d.pmnt_amt) FROM sdb1_i_pt_pmnt p JOIN sdb1_i_pt_pmntdtl d "
        "ON p.accd_sn = d.accd_sn AND p.req_sn = d.req_sn WHERE p.accd_sn = 90000101",
    )
    assert inflated == [(12, 3000)]


def test_pmnt_join_inflation_true_and_inflated_sum(loaded):
    # 손계산: 상세 1행 500, 심사결과만 다른 지급사유 2행과 7키 조인하면 2행, 합 1000
    assert one(loaded, "SELECT sum(pmnt_amt) FROM sdb1_i_pt_pmntdtl WHERE accd_sn = 90000201") == [
        (500,)
    ]
    inflated = one(
        loaded,
        "SELECT count(*), sum(d.pmnt_amt) FROM sdb1_i_pt_pmnt p JOIN sdb1_i_pt_pmntdtl d "
        "USING (accd_sn, req_sn, sctr_cd, pol_sn, vctm_sn, pmnt_resn_cd, pmnt_dt) "
        "WHERE p.accd_sn = 90000201",
    )
    assert inflated == [(2, 1000)]


def test_r1_boundary_counts(loaded):
    rows = one(
        loaded,
        "SELECT a.join_sn, count(*), count(DISTINCT a.accd_sn) FROM sdb1_i_pt_accd a "
        "WHERE a.accd_dt BETWEEN '201807' AND '202006' "
        "AND EXISTS (SELECT 1 FROM sdb1_i_pt_cont c WHERE c.accd_sn = a.accd_sn "
        "AND c.req_sn = a.req_sn AND c.ins_gbn_cd = '17') "
        "AND a.join_sn IN (9000701, 9000702, 9000703) GROUP BY a.join_sn ORDER BY a.join_sn",
    )
    # 5건인 사람, 4건인 사람, ACCD_SN 기준 4건이지만 (ACCD_SN, REQ_SN) 기준 5건인 사람
    assert rows == [(9000701, 5, 5), (9000702, 4, 4), (9000703, 5, 4)]


def test_null_conversions_are_loaded_as_null(loaded):
    # manifest 와 같은 18행에서 join_sn, join_sn_typ 이 함께 NULL, 0 은 남지 않는다
    assert one(
        loaded,
        "SELECT count(*) FILTER (WHERE join_sn IS NULL), "
        "count(*) FILTER (WHERE join_sn_typ IS NULL), count(*) FILTER (WHERE join_sn = 0) "
        "FROM sdb1_i_pt_vctm",
    ) == [(18, 18, 0)]


# ------------------------------------------------------------------ replace


def test_existing_data_is_refused_without_replace_and_left_alone(env, processed):
    conn = env.connect(autocommit=True)
    load(conn, processed)
    before = env.snapshot()
    with pytest.raises(LoadError) as info:
        load(conn, processed)
    assert "already contain data" in str(info.value)
    assert env.snapshot() == before


def test_partially_filled_table_is_refused_and_nothing_changes(env, processed):
    env.run("INSERT INTO {s}.sdb1_i_ct_rlps (row_id, join_sn, pol_sn) VALUES (1, 1, 1)")
    with pytest.raises(LoadError):
        load(env.connect(autocommit=True), processed)
    counts = env.counts()
    assert counts["sdb1_i_ct_rlps"] == 1 and sum(counts.values()) == 1


def test_replace_succeeds_and_swaps_data(env, base_dir, processed, tmp_path):
    conn = env.connect(autocommit=False)
    load(conn, processed)

    def edit(d: Path) -> None:
        set_field(d, "sdb1_i_pt_pmntdtl", 1, "pmnt_amt", "101")
        rewrite_manifest(
            d, lambda m: m["amount_sums"].update({"sdb1_i_pt_pmntdtl.pmnt_amt": 13851})
        )

    new = other_dir(base_dir, tmp_path, edit)
    assert load(conn, new, replace=True) == manifest_rows(new)
    got = env.admin.execute(f"SELECT sum(pmnt_amt) FROM {env.schema}.sdb1_i_pt_pmntdtl").fetchone()
    assert got == (13851,)


def tamper_hash(d: Path) -> None:
    with open(d / TABLES[2].csv_file, "ab") as f:
        f.write(b"\n")


def tamper_constraint(d: Path) -> None:
    set_field(d, "sdb1_i_ct_cont", 2, "ct_cncls_dt", "ZZZZZZ")


def tamper_sum(d: Path) -> None:
    rewrite_manifest(d, lambda m: m["amount_sums"].update({"sdb1_i_ct_cont.ct_py_amt": 1}))


def tamper_file_swapped_values(d: Path) -> None:
    set_field(d, "sdb1_i_pt_pmntdtl", 1, "pmnt_amt", "999")


@pytest.mark.parametrize(
    "tamper", [tamper_hash, tamper_constraint, tamper_sum, tamper_file_swapped_values]
)
def test_replace_error_keeps_previous_data(env, base_dir, processed, tmp_path, tamper):
    conn = env.connect(autocommit=True)
    load(conn, processed)
    before = env.snapshot()
    bad = other_dir(base_dir, tmp_path, tamper)
    with pytest.raises(LoadError):
        load(conn, bad, replace=True)
    assert env.snapshot() == before


def test_replace_content_check_failure_keeps_previous_data(env, processed, base_dir, tmp_path):
    conn = env.connect(autocommit=True)
    load(conn, processed)
    before = env.snapshot()
    env.run(TRIGGER_SQL)
    with pytest.raises(LoadError) as info:
        load(conn, processed, replace=True)
    assert "content check failed" in str(info.value)
    assert env.snapshot() == before


def test_replace_with_external_foreign_key_fails_safely(env, processed):
    conn = env.connect(autocommit=True)
    load(conn, processed)
    env.run("CREATE TABLE {s}.ext (row_id bigint REFERENCES {s}.sdb1_i_ct_cont (row_id))")
    env.run("INSERT INTO {s}.ext VALUES (1)")
    before = env.snapshot()
    with pytest.raises(LoadError) as info:
        load(conn, processed, replace=True)
    assert "sqlstate=0A000" in str(info.value) and "stage=truncate" in str(info.value)
    assert env.snapshot() == before
    assert env.admin.execute(f"SELECT count(*) FROM {env.schema}.ext").fetchone() == (1,)


# ------------------------------------------------------------------ 테이블 구조


@pytest.mark.parametrize(
    "ddl",
    [
        "DROP TABLE {s}.sdb1_i_pt_vctm",
        "ALTER TABLE {s}.sdb1_i_ct_cont ALTER COLUMN sctr_cd TYPE varchar(3)",
        "ALTER TABLE {s}.sdb1_i_ct_cont ADD COLUMN extra int",
        "ALTER TABLE {s}.sdb1_i_ct_cont ALTER COLUMN pol_sn DROP NOT NULL",
        "ALTER TABLE {s}.sdb1_i_ct_rlps ALTER COLUMN com_sn SET NOT NULL",
        "ALTER TABLE {s}.sdb1_i_ct_rlps RENAME COLUMN com_sn TO com_sn2",
        "ALTER TABLE {s}.sdb1_i_ct_rlps ALTER COLUMN com_sn TYPE integer",
        "CREATE TABLE {s}.child () INHERITS ({s}.sdb1_i_pt_pmnt)",
    ],
)
def test_changed_table_structure_is_refused(env, processed, ddl):
    env.run(ddl)
    with pytest.raises(LoadError) as info:
        load(env.connect(autocommit=True), processed)
    assert "stage=" not in str(info.value) or "structure" in str(info.value)
    existing = [
        n
        for n in NAMES
        if env.admin.execute("SELECT to_regclass(%s)", [f"{env.schema}.{n}"]).fetchone()[0]
    ]
    for n in existing:
        assert env.count(n) == 0


def test_view_instead_of_table_is_refused(env, processed):
    env.run("DROP TABLE {s}.sdb1_i_pt_vctm")
    env.run("CREATE VIEW {s}.sdb1_i_pt_vctm AS SELECT 1::bigint AS row_id")
    with pytest.raises(LoadError) as info:
        load(env.connect(autocommit=True), processed)
    assert "not a plain table" in str(info.value)


# ---- 파일·manifest 불일치 (DB 는 비어 있어야 한다)


def rm_file(d: Path) -> None:
    (d / TABLES[4].csv_file).unlink()


def add_file(d: Path) -> None:
    (d / "extra.csv").write_text("x\n")


def symlink_file(d: Path) -> None:
    target = d.parent / "outside.csv"
    shutil.copy(d / TABLES[0].csv_file, target)
    (d / TABLES[0].csv_file).unlink()
    os.symlink(target, d / TABLES[0].csv_file)


def bad_header(d: Path) -> None:
    p = d / TABLES[5].csv_file
    p.write_bytes(p.read_bytes().replace(b"accd_sn", b"accd_sx", 1))
    refresh_hash(d, TABLES[5].csv_file)


def bad_rows(d: Path) -> None:
    rewrite_manifest(d, lambda m: m["output_files"][TABLES[5].csv_file].update(rows=3))


def bad_amount(d: Path) -> None:
    rewrite_manifest(d, lambda m: m["amount_sums"].update({"sdb1_i_ct_mgg.mgg_amt_sum": 1}))


def bad_null_count(d: Path) -> None:
    rewrite_manifest(d, lambda m: m["null_conversions"].update({"sdb1_i_ct_cont.ct_rst_dt": 1}))


def bad_period(d: Path) -> None:
    rewrite_manifest(
        d, lambda m: m["valid_periods"]["sdb1_i_ct_mgg_valid"].update(first_ym="201807")
    )


def bad_period_last(d: Path) -> None:
    rewrite_manifest(
        d, lambda m: m["valid_periods"]["sdb1_i_ct_cont_valid"].update(last_ym="202005")
    )


def rehash_value_change(d: Path) -> None:
    set_field(d, "sdb1_i_pt_pmntdtl", 3, "pmnt_amt", "301")


def rehash_check_violation(d: Path) -> None:
    set_field(d, "sdb1_i_ct_cont", 1, "row_id", "0")


def rehash_unique_violation(d: Path) -> None:
    set_field(d, "sdb1_i_pt_vctm", 2, "row_id", "1")


def rehash_row_id_gap(d: Path) -> None:
    set_field(d, "sdb1_i_ct_rlps", 3, "row_id", "50")


def rehash_orphan_valid(d: Path) -> None:
    set_field(d, "sdb1_i_ct_cont_valid", 2, "row_id", "5000")


def rehash_type_error(d: Path) -> None:
    set_field(d, "sdb1_i_ct_rlps", 2, "pol_sn", "abc")


@pytest.mark.parametrize(
    "tamper",
    [
        rm_file,
        add_file,
        symlink_file,
        tamper_hash,
        bad_header,
        bad_rows,
        bad_amount,
        bad_null_count,
        bad_period,
        bad_period_last,
        rehash_value_change,
        rehash_check_violation,
        rehash_unique_violation,
        rehash_row_id_gap,
        rehash_orphan_valid,
        rehash_type_error,
    ],
    ids=lambda f: f.__name__,
)
def test_tampered_input_is_refused_and_nothing_remains(env, processed, tamper):
    tamper(processed)
    conn = env.connect(autocommit=True)
    with pytest.raises(LoadError) as info:
        load(conn, processed)
    assert info.value.__cause__ is None and info.value.__context__ is None
    env.assert_empty()


def test_orphan_valid_rows_are_caught_by_sql_check_without_fk(env, processed):
    env.run("ALTER TABLE {s}.sdb1_i_ct_cont_valid DROP CONSTRAINT sdb1_i_ct_cont_valid_row_id_fkey")
    rehash_orphan_valid(processed)
    with pytest.raises(LoadError) as info:
        load(env.connect(autocommit=True), processed)
    assert "without a parent row" in str(info.value)
    env.assert_empty()


def test_each_manifest_mismatch_is_reported_specifically(env, processed, base_dir, tmp_path):
    expected = {
        bad_amount: "mgg_amt_sum sum differs",
        bad_null_count: "ct_rst_dt NULL count differs",
        bad_period: "period range differs",
        rehash_row_id_gap: "row_id is not 1..N",
        rehash_value_change: "pmnt_amt sum differs",
    }
    for tamper, fragment in expected.items():
        d = tmp_path / tamper.__name__
        shutil.copytree(base_dir, d)
        tamper(d)
        with pytest.raises(LoadError) as info:
            load(env.connect(autocommit=True), d)
        assert fragment in str(info.value), (tamper.__name__, str(info.value))
    env.assert_empty()


def test_file_changed_between_check_and_copy_is_refused(env, processed, monkeypatch):
    real = load_mod._copy_table

    def swap_then_copy(cur, schema, source, ctx):
        if source.table.name == "sdb1_i_pt_pmntdtl":
            path = processed / source.table.csv_file
            data = path.read_bytes()
            assert b",100\n" in data
            with open(path, "r+b") as f:  # 같은 파일을 제자리에서 바꾼다 (길이 같음)
                f.write(data.replace(b",100\n", b",900\n", 1))
        return real(cur, schema, source, ctx)

    monkeypatch.setattr(load_mod, "_copy_table", swap_then_copy)
    with pytest.raises(LoadError) as info:
        load(env.connect(autocommit=True), processed)
    assert "changed during load" in str(info.value)
    env.assert_empty()


TRIGGER_SQL = (
    "CREATE FUNCTION {s}.zz() RETURNS trigger LANGUAGE plpgsql AS "
    "$$ BEGIN NEW.sctr_cd := 'ZZ'; RETURN NEW; END $$; "
    "CREATE TRIGGER zz BEFORE INSERT ON {s}.sdb1_i_ct_cont "
    "FOR EACH ROW EXECUTE FUNCTION {s}.zz()"
)


def test_content_check_catches_value_changed_by_trigger(env, processed):
    env.run(TRIGGER_SQL)
    with pytest.raises(LoadError) as info:
        load(env.connect(autocommit=True), processed)
    assert "content check failed: sdb1_i_ct_cont" in str(info.value)
    env.assert_empty()


# ------------------------------------------------------------------ 잠금, 권한, ANALYZE


def test_lock_wait_ends_with_safe_error(env, processed, monkeypatch):
    holder = env.connect(autocommit=False)
    holder.execute("LOCK TABLE sdb1_i_pt_pmnt IN ACCESS SHARE MODE")
    monkeypatch.setattr(load_mod, "LOCK_TIMEOUT_MS", 300)
    start = time.monotonic()
    with pytest.raises(LoadError) as info:
        load(env.connect(autocommit=True), processed)
    assert time.monotonic() - start < 5
    assert "sqlstate=55P03" in str(info.value) and "stage=lock" in str(info.value)
    holder.rollback()
    env.assert_empty()


def test_readonly_account_cannot_load(env, processed):
    conn = psycopg.connect(env.conninfo("READONLY"), autocommit=True)
    env._open.append(conn)
    with pytest.raises(LoadError) as info:
        load(conn, processed)
    assert "sqlstate=42501" in str(info.value)
    env.assert_empty()


def test_analyze_failure_only_warns(env, processed, monkeypatch, caplog):
    monkeypatch.setattr(
        load_mod,
        "_analysis_statement",
        lambda schema, name: sql.SQL("ANALYZE {}").format(sql.Identifier(schema, "no_such_zz")),
    )
    caplog.set_level(logging.WARNING)
    counts = load(env.connect(autocommit=False), processed)
    assert counts == manifest_rows(processed) and env.counts() == counts
    warnings = [r for r in caplog.records if "ANALYZE" in r.getMessage()]
    assert len(warnings) == 10
    assert "sqlstate=42P01" in warnings[0].getMessage()


def test_analyze_updates_statistics(env, processed):
    load(env.connect(autocommit=True), processed)
    # reltuples 는 ANALYZE(또는 VACUUM)가 채운다. 적재만으로는 -1 이다
    tuples = env.admin.execute(
        "SELECT reltuples::bigint FROM pg_class WHERE oid = to_regclass(%s)",
        [f"{env.schema}.sdb1_i_ct_cont"],
    ).fetchone()[0]
    assert tuples == 26


# ------------------------------------------------------------------ 값 유출


LEAKS = {
    "unique": ("sdb1_i_ct_rlps", "pol_sn", "424242424242"),
    "check": ("sdb1_i_ct_cont", "ct_cncls_dt", "ZQZQZQ"),
    "type": ("sdb1_i_ct_rlps", "pol_sn", "LEAKTYPE7731"),
    "fk": ("sdb1_i_ct_cont_valid", "row_id", "777000777"),
}


def make_leaky(d: Path, kind: str, env: Env) -> str:
    table, column, value = LEAKS[kind]
    if kind == "unique":
        env.run("CREATE UNIQUE INDEX uq_leak ON {s}.sdb1_i_ct_rlps (pol_sn)")
        set_field(d, table, 1, column, value)
        set_field(d, table, 2, column, value)
    else:
        set_field(d, table, 2, column, value)
    return value


def all_text(err: BaseException) -> str:
    parts = [str(err), repr(err), repr(err.args), "".join(traceback.format_exception(err))]
    chain = err
    while chain is not None:
        parts.append(repr(chain))
        chain = chain.__cause__ or chain.__context__
    return "\n".join(parts)


@pytest.mark.parametrize("kind", list(LEAKS))
def test_errors_do_not_leak_values_or_password(env, processed, kind, caplog):
    caplog.set_level(logging.DEBUG)
    value = make_leaky(processed, kind, env)
    password = env.settings["POSTGRES_ADMIN_PASSWORD"]
    conn = env.connect(autocommit=False)
    with pytest.raises(LoadError) as info:
        load(conn, processed)
    err = info.value
    assert err.__cause__ is None and err.__context__ is None
    text = all_text(err)
    assert value not in text and password not in text
    assert value not in caplog.text and password not in caplog.text
    assert "sqlstate=" in str(err) and f"table={LEAKS[kind][0]}" in str(err)
    env.assert_empty()


def cli_env(monkeypatch, env: Env, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # .env 없는 폴더
    for key, value in env.settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PGOPTIONS", f"-c search_path={env.schema}")
    get_settings.cache_clear()


def test_cli_loads_and_prints_only_row_counts(env, processed, monkeypatch, capsys, tmp_path):
    cli_env(monkeypatch, env, tmp_path)
    try:
        assert load_mod.main(["--processed", str(processed)]) == 0
        out = capsys.readouterr()
        assert out.err == ""
        for name, rows in manifest_rows(processed).items():
            assert f"{name}: {rows}" in out.out
        assert env.counts() == manifest_rows(processed)
        # 두 번째는 데이터가 있어서 거부, --replace 면 성공
        assert load_mod.main(["--processed", str(processed)]) == 2
        err = capsys.readouterr().err
        assert err.startswith("error: ") and "Traceback" not in err
        assert load_mod.main(["--processed", str(processed), "--replace"]) == 0
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("kind", list(LEAKS))
def test_cli_output_does_not_leak(env, processed, kind, monkeypatch, capsys, tmp_path):
    value = make_leaky(processed, kind, env)
    cli_env(monkeypatch, env, tmp_path)
    try:
        assert load_mod.main(["--processed", str(processed)]) == 2
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr()
    text = out.out + out.err
    assert value not in text and env.settings["POSTGRES_ADMIN_PASSWORD"] not in text
    assert "Traceback" not in text and out.out == ""


def test_cli_connection_failure_message_only(env, processed, monkeypatch, capsys, tmp_path):
    cli_env(monkeypatch, env, tmp_path)
    monkeypatch.setenv("POSTGRES_PORT", "1")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "2")
    try:
        assert load_mod.main(["--processed", str(processed)]) == 2
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr()
    text = out.out + out.err
    assert env.settings["POSTGRES_ADMIN_PASSWORD"] not in text
    assert env.settings["POSTGRES_ADMIN_USER"] not in text and "Traceback" not in text
    assert out.err.startswith("error: ")


def test_content_check_bytes_equal_for_every_table(env, processed):
    """COPY TO 로 받은 바이트의 SHA-256 이 파일과 같다 (load 의 내용 검사와 같은 방식)."""
    load(env.connect(autocommit=True), processed)
    conn = env.connect(autocommit=True)
    for t in TABLES:
        order = "row_id" + (", valid_start_ym" if t.parent else "")
        stmt = (
            f"COPY (SELECT {', '.join(t.db_column_names)} FROM {t.name} ORDER BY {order}) "
            "TO STDOUT (FORMAT csv, HEADER true, DELIMITER ',', NULL '', ENCODING 'UTF8')"
        )
        digest = hashlib.sha256()
        with conn.cursor() as cur, cur.copy(stmt) as copy:
            for data in copy:
                digest.update(data)
        assert (
            digest.hexdigest() == hashlib.sha256((processed / t.csv_file).read_bytes()).hexdigest()
        )
