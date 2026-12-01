"""적재기 중 DB 없이 확인할 수 있는 것: 적재 전 파일 검사, 오류 메시지에 값이 없는지, CLI 설정 오류.

DB 를 건드리기 전에 끝나야 하는 검사이므로 가짜 연결(DB 를 쓰면 실패)을 넘긴다.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import traceback
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from scenarios import write_scenario_csvs

from nl2sql_core.data import load as load_mod
from nl2sql_core.data.load import LoadError, load
from nl2sql_core.data.preprocess import MANIFEST_NAME, preprocess
from nl2sql_core.data.schema import TABLES

FAKE = "LEAKVALUE-7731"


class NoDbConn:
    """DB 를 쓰려고 하면 실패하는 가짜 연결."""

    def __init__(self, status: TransactionStatus = TransactionStatus.IDLE) -> None:
        self.info = SimpleNamespace(transaction_status=status)

    def transaction(self):
        raise AssertionError("DB 에 닿으면 안 된다")


@pytest.fixture(scope="module")
def base_dir(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("loadunit")
    write_scenario_csvs(base / "raw")
    preprocess(base / "raw", base / "processed")
    return base / "processed"


@pytest.fixture
def processed(base_dir, tmp_path) -> Path:
    dest = tmp_path / "processed"
    shutil.copytree(base_dir, dest)
    return dest


def rewrite_manifest(directory: Path, edit) -> None:
    path = directory / MANIFEST_NAME
    obj = json.loads(path.read_text())
    edit(obj)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def refresh_hash(directory: Path, name: str) -> None:
    sha = hashlib.sha256((directory / name).read_bytes()).hexdigest()
    rewrite_manifest(directory, lambda m: m["output_files"][name].update(sha256=sha))


def assert_clean_error(err: LoadError) -> None:
    assert err.__cause__ is None and err.__context__ is None
    assert FAKE not in str(err) + repr(err) + repr(err.args)


def fails(directory: Path, fragment: str) -> LoadError:
    with pytest.raises(LoadError) as info:
        load(NoDbConn(), directory)
    assert fragment in str(info.value), str(info.value)
    assert_clean_error(info.value)
    return info.value


def test_unchanged_folder_passes_file_checks_up_to_db(processed):
    # 파일 검사를 통과하면 DB 를 쓰려고 하므로 가짜 연결의 AssertionError 가 난다
    with pytest.raises(LoadError) as info:
        load(NoDbConn(), processed)
    assert "stage=" in str(info.value) and "AssertionError" in str(info.value)


def test_connection_already_in_transaction_is_refused(processed):
    for status in (TransactionStatus.INTRANS, TransactionStatus.INERROR):
        with pytest.raises(LoadError) as info:
            load(NoDbConn(status), processed)
        assert "already in a transaction" in str(info.value)


def test_missing_file(processed):
    (processed / TABLES[3].csv_file).unlink()
    fails(processed, f"missing={TABLES[3].csv_file}")


def test_missing_manifest(processed):
    (processed / MANIFEST_NAME).unlink()
    fails(processed, MANIFEST_NAME)


def test_extra_file(processed):
    (processed / f"{FAKE}.csv").write_text("x\n")
    err = fails(processed, "unexpected_count=1")
    assert FAKE not in str(err)


def test_symlinked_csv(processed, tmp_path):
    target = tmp_path / "elsewhere.csv"
    name = TABLES[0].csv_file
    shutil.copy(processed / name, target)
    (processed / name).unlink()
    os.symlink(target, processed / name)
    fails(processed, "not a regular file")


def test_symlinked_folder(processed, tmp_path):
    link = tmp_path / "link"
    os.symlink(processed, link)
    fails(link, "not a regular directory")


def test_not_a_folder(tmp_path):
    fails(tmp_path / "nope", "not a regular directory")


def test_hash_mismatch(processed):
    with open(processed / TABLES[0].csv_file, "ab") as f:
        f.write(b"\n")
    fails(processed, "sha256 differs")


def test_header_mismatch_even_with_matching_hash(processed):
    name = TABLES[1].csv_file
    path = processed / name
    path.write_bytes(path.read_bytes().replace(b"row_id,", b"id,", 1))
    refresh_hash(processed, name)
    fails(processed, "header differs")


def test_manifest_row_count_mismatch(processed):
    name = TABLES[1].csv_file
    rewrite_manifest(processed, lambda m: m["output_files"][name].update(rows=999))
    fails(processed, "row count differs")


def test_invalid_manifest(processed):
    (processed / MANIFEST_NAME).write_text("{}")
    fails(processed, "manifest")


def test_describe_never_uses_exception_text():
    for exc in (
        OSError(FAKE),
        ValueError(FAKE),
        psycopg.errors.UniqueViolation(f"duplicate key value ({FAKE})"),
        psycopg.OperationalError(f"connection to host {FAKE} failed"),
    ):
        text = load_mod._describe(exc, load_mod._Context("copy", "sdb1_i_ct_cont"))
        assert FAKE not in text
        assert "table=sdb1_i_ct_cont" in text and f"error={type(exc).__name__}" in text


def test_describe_picks_only_known_names_and_line_numbers():
    class Diag:
        constraint_name = f"sdb1_i_ct_cont_{FAKE.lower().replace('-', '_')}_check"
        column_name = FAKE
        context = f'COPY sdb1_i_ct_cont, line 12, column pol_sn: "{FAKE}"'

    class Err(psycopg.errors.CheckViolation):
        diag = Diag()  # diag 는 읽기 전용 속성이라 클래스에서 바꿔 끼운다

    exc = Err("x")
    text = load_mod._describe(exc, load_mod._Context("copy", "sdb1_i_ct_cont"))
    assert FAKE not in text and FAKE.lower() not in text
    assert "file_line=12" in text
    assert "column=" not in text  # 알려진 컬럼 이름이 아니므로 뺀다


def test_describe_context_without_copy_prefix_has_no_line():
    class Diag:
        constraint_name = None
        column_name = "pol_sn"
        context = f'SQL function "{FAKE}" line 99'

    class Err(psycopg.errors.CheckViolation):
        diag = Diag()

    exc = Err("x")
    text = load_mod._describe(exc, load_mod._Context("copy", "sdb1_i_ct_cont"))
    assert "file_line" not in text and "column=pol_sn" in text and FAKE not in text


def test_load_error_from_unexpected_exception_has_no_chain(processed, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError(FAKE)

    monkeypatch.setattr(load_mod, "_open_sources", boom)
    err = fails(processed, "error=RuntimeError")
    assert traceback.format_exception(err) and FAKE not in "".join(traceback.format_exception(err))


def test_keyboard_interrupt_is_not_swallowed(processed, monkeypatch):
    def stop(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(load_mod, "_open_sources", stop)
    with pytest.raises(KeyboardInterrupt):
        load(NoDbConn(), processed)


def test_cli_settings_error_is_safe(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)  # .env 없는 폴더
    for key in ("POSTGRES_ADMIN_PASSWORD", "POSTGRES_READONLY_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    from nl2sql_core.config import get_settings

    get_settings.cache_clear()
    try:
        code = load_mod.main(["--processed", str(tmp_path)])
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr()
    assert code == 2 and "settings" in out.err and out.out == ""
    assert "Traceback" not in out.err


def test_cli_connection_failure_is_safe(monkeypatch, capsys, tmp_path):
    secret = "pw-SECRET-4410"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("POSTGRES_PORT", "1")
    monkeypatch.setenv("POSTGRES_ADMIN_USER", "user-SECRET-4410")
    monkeypatch.setenv("POSTGRES_ADMIN_PASSWORD", secret)
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", secret)
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "2")
    from nl2sql_core.config import get_settings

    get_settings.cache_clear()
    try:
        code = load_mod.main(["--processed", str(tmp_path)])
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 2 and out.out == ""
    assert "SECRET-4410" not in text and "127.0.0.1" not in text and "Traceback" not in text
    assert "failed" in out.err
