"""DB 통합 테스트용 픽스처.

접속 정보는 os.environ에서 읽고, 없으면 저장소 루트 `.env`를 단순 파싱한다.
(T03 설정 로더가 생기면 그것으로 바꿀 예정.)
DB에 접속할 수 없으면 테스트를 skip 한다.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[2]
KEYS = (
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_ADMIN_USER",
    "POSTGRES_ADMIN_PASSWORD",
    "POSTGRES_READONLY_USER",
    "POSTGRES_READONLY_PASSWORD",
)


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


@pytest.fixture(scope="session")
def db_settings() -> dict[str, str]:
    file_values = _parse_dotenv(ROOT / ".env")
    settings = {k: os.environ.get(k) or file_values.get(k, "") for k in KEYS}
    missing = [k for k, v in settings.items() if not v]
    if missing:
        pytest.skip(f"DB 접속 정보 없음: {', '.join(missing)}")
    return settings


def _conninfo(settings: dict[str, str], role: str) -> str:
    return psycopg.conninfo.make_conninfo(
        host=settings["POSTGRES_HOST"],
        port=settings["POSTGRES_PORT"],
        dbname=settings["POSTGRES_DB"],
        user=settings[f"POSTGRES_{role}_USER"],
        password=settings[f"POSTGRES_{role}_PASSWORD"],
        connect_timeout=3,
    )


def _connect(settings: dict[str, str], role: str) -> psycopg.Connection:
    try:
        return psycopg.connect(_conninfo(settings, role), autocommit=True)
    except psycopg.OperationalError as exc:
        pytest.skip(f"DB 접속 불가 ({role}): {exc}")


@pytest.fixture
def admin_conn(db_settings: dict[str, str]) -> Iterator[psycopg.Connection]:
    conn = _connect(db_settings, "ADMIN")
    yield conn
    conn.close()


@pytest.fixture
def reader_conn(db_settings: dict[str, str]) -> Iterator[psycopg.Connection]:
    conn = _connect(db_settings, "READONLY")
    yield conn
    conn.close()
