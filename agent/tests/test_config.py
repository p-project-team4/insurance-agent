"""설정 로더(nl2sql_core.config) 단위 테스트.

실제 루트 `.env`에 의존하지 않도록 `_env_file=None`을 쓰거나 tmp_path의 임시 .env를 쓴다.
"""

from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict
from pydantic import ValidationError

from nl2sql_core.config import Settings, get_settings

ENV_NAMES = [
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_ADMIN_USER",
    "POSTGRES_ADMIN_PASSWORD",
    "POSTGRES_READONLY_USER",
    "POSTGRES_READONLY_PASSWORD",
    "DB_CONNECT_TIMEOUT_SECONDS",
    "QUERY_TIMEOUT_SECONDS",
    "QUERY_MAX_ROWS",
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_API_KEY",
]

ADMIN_PW = "admin-secret-pw"
READER_PW = "reader-secret-pw"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """셸이나 다른 테스트가 남긴 환경 변수를 지우고 캐시를 비운다."""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_ADMIN_PASSWORD", ADMIN_PW)
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", READER_PW)


def make(**kwargs) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_defaults(required_env: None) -> None:
    s = make()
    assert s.postgres_host == "localhost"
    assert s.postgres_port == 5432
    assert s.postgres_db == "nl2sql"
    assert s.postgres_admin_user == "nl2sql_admin"
    assert s.postgres_readonly_user == "nl2sql_reader"
    assert s.postgres_admin_password.get_secret_value() == ADMIN_PW
    assert s.postgres_readonly_password.get_secret_value() == READER_PW
    assert s.query_timeout_seconds == 30
    assert s.db_connect_timeout_seconds == 5
    assert s.query_max_rows == 10000
    assert s.llm_provider == "fake"
    assert s.llm_model is None
    assert s.llm_api_key is None


def test_env_overrides(required_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "db.internal")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    monkeypatch.setenv("QUERY_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("QUERY_MAX_ROWS", "100")
    monkeypatch.setenv("DB_CONNECT_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("LLM_MODEL", "some-model")
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    s = make()
    assert s.postgres_host == "db.internal"
    assert s.postgres_port == 6543
    assert s.query_timeout_seconds == 5
    assert s.query_max_rows == 100
    assert s.db_connect_timeout_seconds == 2
    assert s.llm_model == "some-model"
    assert s.llm_api_key is not None
    assert s.llm_api_key.get_secret_value() == "sk-test"


def test_missing_readonly_password_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_ADMIN_PASSWORD", ADMIN_PW)
    with pytest.raises(ValidationError):
        make()


def test_empty_readonly_password_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_ADMIN_PASSWORD", ADMIN_PW)
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", "")
    with pytest.raises(ValidationError):
        make()


@pytest.mark.parametrize("admin", [None, ""])
def test_admin_password_is_optional(monkeypatch: pytest.MonkeyPatch, admin: str | None) -> None:
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", READER_PW)
    if admin is not None:
        monkeypatch.setenv("POSTGRES_ADMIN_PASSWORD", admin)
    s = make()
    assert s.postgres_admin_password is None
    assert conninfo_to_dict(s.readonly_dsn())["password"] == READER_PW
    with pytest.raises(ValueError) as e:
        s.admin_dsn()
    assert READER_PW not in str(e.value)


@pytest.mark.parametrize("port", ["0", "65536", "-1", "abc"])
def test_invalid_port_raises(
    required_env: None, monkeypatch: pytest.MonkeyPatch, port: str
) -> None:
    monkeypatch.setenv("POSTGRES_PORT", port)
    with pytest.raises(ValidationError):
        make()


@pytest.mark.parametrize("port", ["1", "65535"])
def test_port_bounds_ok(required_env: None, monkeypatch: pytest.MonkeyPatch, port: str) -> None:
    monkeypatch.setenv("POSTGRES_PORT", port)
    assert make().postgres_port == int(port)


@pytest.mark.parametrize(
    "name", ["QUERY_TIMEOUT_SECONDS", "QUERY_MAX_ROWS", "DB_CONNECT_TIMEOUT_SECONDS"]
)
@pytest.mark.parametrize("value", ["0", "-5"])
def test_non_positive_query_limits_raise(
    required_env: None, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        make()


def test_unknown_llm_provider_raises(required_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(ValidationError):
        make()


def test_dsns_have_correct_parts(required_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "db.internal")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    monkeypatch.setenv("POSTGRES_DB", "nl2sql_test")
    s = make()

    admin = conninfo_to_dict(s.admin_dsn())
    assert admin == {
        "host": "db.internal",
        "port": "6543",
        "dbname": "nl2sql_test",
        "user": "nl2sql_admin",
        "password": ADMIN_PW,
    }
    reader = conninfo_to_dict(s.readonly_dsn())
    assert reader == {
        "host": "db.internal",
        "port": "6543",
        "dbname": "nl2sql_test",
        "user": "nl2sql_reader",
        "password": READER_PW,
    }


@pytest.mark.parametrize(
    "password",
    ["p@ss w'rd", "a=b c\\d", "한글비번!#$%", "x'; DROP TABLE t; --", " lead and trail "],
)
def test_special_char_password_roundtrips(password: str) -> None:
    s = make(POSTGRES_ADMIN_PASSWORD=password, POSTGRES_READONLY_PASSWORD=password)
    assert conninfo_to_dict(s.admin_dsn())["password"] == password
    assert conninfo_to_dict(s.readonly_dsn())["password"] == password


def test_secrets_hidden_in_repr_and_str(
    required_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-very-secret")
    s = make()
    for text in (repr(s), str(s), repr(s.model_dump())):
        assert ADMIN_PW not in text
        assert READER_PW not in text
        assert "sk-very-secret" not in text


def test_get_settings_is_cached(required_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(Path(__file__).parent)  # 루트 .env를 읽지 않도록 .env 없는 곳으로 이동
    first = get_settings()
    assert get_settings() is first

    monkeypatch.setenv("POSTGRES_HOST", "changed-host")
    assert get_settings().postgres_host == "localhost"  # 캐시된 값

    get_settings.cache_clear()
    refreshed = get_settings()
    assert refreshed is not first
    assert refreshed.postgres_host == "changed-host"


def test_reads_from_temp_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POSTGRES_HOST=filehost",
                "POSTGRES_PORT=15432",
                "POSTGRES_ADMIN_PASSWORD=file-admin",
                "POSTGRES_READONLY_PASSWORD=file-reader",
                "QUERY_MAX_ROWS=50",
                "LLM_MODEL=",
                "LLM_API_KEY=",
                "UNRELATED_VAR=ignored",
            ]
        ),
        encoding="utf-8",
    )
    s = Settings(_env_file=env_file)
    assert s.postgres_host == "filehost"
    assert s.postgres_port == 15432
    assert s.query_max_rows == 50
    assert s.postgres_admin_password.get_secret_value() == "file-admin"
    assert s.llm_model is None
    assert s.llm_api_key is None


def test_env_var_beats_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "POSTGRES_HOST=filehost\nPOSTGRES_ADMIN_PASSWORD=a\nPOSTGRES_READONLY_PASSWORD=b\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("POSTGRES_HOST", "envhost")
    assert Settings(_env_file=env_file).postgres_host == "envhost"


def test_env_example_is_complete() -> None:
    """`.env.example`이 계약된 변수를 모두 담고 비밀 값은 비어 있는지 확인한다."""
    example = Path(__file__).resolve().parents[1] / ".env.example"
    lines = [
        line.strip()
        for line in example.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    values = dict(line.split("=", 1) for line in lines)
    assert set(values) == set(ENV_NAMES)
    for secret in ("POSTGRES_ADMIN_PASSWORD", "POSTGRES_READONLY_PASSWORD", "LLM_API_KEY"):
        assert values[secret] in ("", "change-me")
