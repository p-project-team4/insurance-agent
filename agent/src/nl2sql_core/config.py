"""환경 변수(또는 루트 `.env`)에서 설정을 읽는 타입 있는 로더.

다른 모듈은 `get_settings()`만 통해 설정을 얻는다.
- 서비스 조회: `readonly_dsn()` (읽기 전용 계정)
- DDL·적재: `admin_dsn()` (관리자 계정)

우선순위: 생성자 인자 > 환경 변수 > `.env` 파일 > 기본값.
테스트에서는 `Settings(_env_file=None, ...)`로 파일 로딩을 끄고,
`get_settings.cache_clear()`로 캐시를 비운다.
"""

from functools import lru_cache
from typing import Literal

from psycopg.conninfo import make_conninfo
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 지금 허용하는 LLM 공급자. 실제 공급자를 추가할 때 여기에 값을 늘리고,
# `fake`가 아닌 공급자는 `llm_api_key`가 비어 있으면 오류를 내는 model_validator를 추가한다.
LLMProvider = Literal["fake"]


class Settings(BaseSettings):
    """애플리케이션 설정. 필드 이름은 환경 변수 이름의 소문자형이다 (대소문자 무시)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # PostgreSQL 접속
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "nl2sql"
    postgres_admin_user: str = "nl2sql_admin"
    postgres_admin_password: SecretStr | None = None  # DDL·적재할 때만 필요
    postgres_readonly_user: str = "nl2sql_reader"
    postgres_readonly_password: SecretStr

    # 쿼리 실행기 제한
    db_connect_timeout_seconds: int = Field(default=5, gt=0)  # DB 접속 대기 제한(초)
    query_timeout_seconds: int = Field(default=30, gt=0)
    query_max_rows: int = Field(default=10000, gt=0)

    # LLM
    llm_provider: LLMProvider = "fake"
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None

    @field_validator("postgres_admin_password", mode="before")
    @classmethod
    def _admin_empty_to_none(cls, value: object) -> object:
        # 관리자 비밀번호는 선택값이다. 빈 값은 '설정 안 함'으로 본다.
        if isinstance(value, str) and not value:
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value():
            return None
        return value

    @field_validator("postgres_readonly_password")
    @classmethod
    def _password_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("비밀번호가 비어 있습니다. 환경 변수나 .env에 값을 넣으세요.")
        return value

    @field_validator("llm_model", "llm_api_key", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        # `.env`의 `LLM_MODEL=`처럼 빈 값은 '설정 안 함'으로 본다.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def _dsn(self, user: str, password: SecretStr) -> str:
        # make_conninfo가 공백·따옴표·역슬래시 등 특수문자를 안전하게 이스케이프한다.
        return make_conninfo(
            host=self.postgres_host,
            port=self.postgres_port,
            dbname=self.postgres_db,
            user=user,
            password=password.get_secret_value(),
        )

    def admin_dsn(self) -> str:
        """관리자 계정 접속 문자열 (DDL·적재용). 비밀번호가 들어 있으니 로그 금지."""
        if self.postgres_admin_password is None:
            raise ValueError(
                "관리자 비밀번호가 없습니다. DDL·적재에는 POSTGRES_ADMIN_PASSWORD가 필요합니다."
            )
        return self._dsn(self.postgres_admin_user, self.postgres_admin_password)

    def readonly_dsn(self) -> str:
        """읽기 전용 계정 접속 문자열 (서비스 조회용). 비밀번호가 들어 있으니 로그 금지."""
        return self._dsn(self.postgres_readonly_user, self.postgres_readonly_password)


@lru_cache
def get_settings() -> Settings:
    """캐시된 설정을 돌려준다. 테스트에서는 `get_settings.cache_clear()`로 비운다."""
    return Settings()
