"""PostgresExecutor 단위 테스트 (실제 DB 접속 없음)."""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

from nl2sql_core.config import get_settings
from nl2sql_core.engine import EngineError
from nl2sql_core.engine.executor import PostgresExecutor


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", "pw-for-test")
    # 로컬 .env 값에 흔들리지 않게 설정값을 고정한다 (환경변수가 .env보다 우선)
    monkeypatch.setenv("DB_CONNECT_TIMEOUT_SECONDS", "5")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _capture(monkeypatch: pytest.MonkeyPatch) -> dict:
    seen: dict = {}

    def fake_connect(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        raise psycopg.OperationalError("fake")

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    return seen


def test_default_connect_passes_connect_timeout_from_settings(monkeypatch):
    seen = _capture(monkeypatch)
    ex = PostgresExecutor(timeout_seconds=1, max_rows=10)
    with pytest.raises(EngineError):
        with ex.session():
            pass
    assert seen["kwargs"]["connect_timeout"] == 5


def test_connect_timeout_injectable(monkeypatch):
    seen = _capture(monkeypatch)
    ex = PostgresExecutor(timeout_seconds=1, max_rows=10, connect_timeout_seconds=2)
    with pytest.raises(EngineError):
        with ex.session():
            pass
    assert seen["kwargs"]["connect_timeout"] == 2


@pytest.mark.parametrize("bad", [0, -1])
def test_connect_timeout_must_be_positive(bad):
    with pytest.raises(ValueError):
        PostgresExecutor(timeout_seconds=1, max_rows=10, connect_timeout_seconds=bad)
