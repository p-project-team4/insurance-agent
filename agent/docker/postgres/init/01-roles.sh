#!/usr/bin/env bash
# 첫 기동(빈 데이터 디렉터리) 때만 실행된다. 볼륨이 이미 있으면 다시 실행되지 않는다.
# 읽기 전용 계정을 만들고, 관리자가 앞으로 만들 테이블도 SELECT 만 가능하게 한다.
set -euo pipefail

: "${POSTGRES_READONLY_USER:?POSTGRES_READONLY_USER is required}"
: "${POSTGRES_READONLY_PASSWORD:?POSTGRES_READONLY_PASSWORD is required}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" \
  -v admin="$POSTGRES_USER" \
  -v reader="$POSTGRES_READONLY_USER" \
  -v reader_password="$POSTGRES_READONLY_PASSWORD" <<'SQL'
CREATE ROLE :"reader" LOGIN PASSWORD :'reader_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

ALTER ROLE :"reader" SET default_transaction_read_only = on;
ALTER ROLE :"reader" SET statement_timeout = '30s';

-- PUBLIC 기본 권한 축소: public 스키마 객체 생성, 임시 테이블 생성을 막는다.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
-- large object 생성도 쓰기이므로 막는다.
REVOKE EXECUTE ON FUNCTION lo_create(oid), lo_creat(integer), lo_from_bytea(oid, bytea)
  FROM PUBLIC;

GRANT CONNECT ON DATABASE :"db" TO :"reader";
GRANT USAGE ON SCHEMA public TO :"reader";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"reader";
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin" IN SCHEMA public
  GRANT SELECT ON TABLES TO :"reader";
SQL

echo "01-roles.sh: read-only role '${POSTGRES_READONLY_USER}' ready"
