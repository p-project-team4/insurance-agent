"""보험 테이블 DDL 적용.

`apply_ddl(conn)`은 현재 `search_path`의 첫 스키마에 10개 테이블을 한 트랜잭션으로 만든다.
이미 같은 이름의 테이블이 있으면 `DuplicateTable` 오류가 나고 전체가 롤백된다.
실행: `python -m nl2sql_core.data.ddl` (접속 정보는 설정 로더에서 읽고 출력하지 않는다).
"""

from __future__ import annotations

from pathlib import Path

import psycopg

from nl2sql_core.data.schema import TABLES

DDL_PATH = Path(__file__).resolve().parents[3] / "sql" / "001_insurance_tables.sql"


def read_ddl() -> str:
    return DDL_PATH.read_text(encoding="utf-8")


def apply_ddl(conn: psycopg.Connection) -> None:
    """DDL을 한 트랜잭션으로 적용한다. DROP이나 IF NOT EXISTS는 쓰지 않는다."""
    with conn.transaction():
        conn.execute(read_ddl())


def main() -> None:
    from nl2sql_core.config import get_settings

    with psycopg.connect(get_settings().admin_dsn()) as conn:
        apply_ddl(conn)
    print(f"테이블 {len(TABLES)}개를 만들었습니다.")


if __name__ == "__main__":
    main()
