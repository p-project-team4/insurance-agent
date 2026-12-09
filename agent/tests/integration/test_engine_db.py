"""엔진 입구 run 을 실제 DB 에서 확인한다 (임시 스키마 t13_ + 읽기 전용 계정).

사례 데이터와 손계산 기대값은 test_compiler_db.py 와 같다 (scenarios.py 의 가상 사례).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from scenarios import write_scenario_csvs

from nl2sql_core.contracts import EmptyReason, EngineStatus, Period, QueryIR, Scope
from nl2sql_core.data.ddl import apply_ddl
from nl2sql_core.data.preprocess import preprocess
from nl2sql_core.data.schema import TABLES
from nl2sql_core.engine import EngineError, PostgresExecutor, run
from nl2sql_core.engine.errors import ExecutionTimeout

pytestmark = pytest.mark.db

SCOPE = Scope(allowed_join_sns=frozenset(range(9_000_000, 9_002_000)))


@pytest.fixture(scope="module")
def processed(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("t13load")
    write_scenario_csvs(base / "raw")
    preprocess(base / "raw", base / "processed")
    return base / "processed"


def _load(admin_conn: psycopg.Connection, processed: Path) -> None:
    for t in TABLES:
        cols = ", ".join(t.db_column_names)
        sql = f"COPY {t.name} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)"
        with admin_conn.cursor() as cur, cur.copy(sql) as copy:
            with open(processed / t.csv_file, "rb") as f:
                while chunk := f.read(1 << 16):
                    copy.write(chunk)


@pytest.fixture
def schema(
    admin_conn: psycopg.Connection, db_settings: dict[str, str], processed: Path
) -> Iterator[str]:
    name = f"t13_{uuid.uuid4().hex[:12]}"
    admin_conn.execute(f"CREATE SCHEMA {name}")
    try:
        admin_conn.execute(f"SET search_path TO {name}")
        apply_ddl(admin_conn)
        _load(admin_conn, processed)
        reader = db_settings["POSTGRES_READONLY_USER"]
        admin_conn.execute(f"GRANT USAGE ON SCHEMA {name} TO {reader}")
        admin_conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {name} TO {reader}")
        yield name
    finally:
        admin_conn.execute("SET search_path TO public")
        admin_conn.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")


def _connector(db_settings: dict[str, str], role: str, schema: str):
    info = psycopg.conninfo.make_conninfo(
        host=db_settings["POSTGRES_HOST"],
        port=db_settings["POSTGRES_PORT"],
        dbname=db_settings["POSTGRES_DB"],
        user=db_settings[f"POSTGRES_{role}_USER"],
        password=db_settings[f"POSTGRES_{role}_PASSWORD"],
        connect_timeout=3,
        options=f"-c search_path={schema}",
    )
    return lambda: psycopg.connect(info)


@pytest.fixture
def ex(db_settings, schema) -> PostgresExecutor:
    return PostgresExecutor(
        _connector(db_settings, "READONLY", schema), timeout_seconds=10, max_rows=100
    )


def make_ir(subject, metrics, role="insured", date_type="accident_month", start="2018-06",
            end="2020-06", group_by=(), period=True):  # fmt: skip
    return QueryIR(
        subject=str(subject),
        role=role,
        metrics=list(metrics),
        period=Period(start=start, end=end, date_type=date_type) if period else None,
        group_by=list(group_by),
    )


def test_normal_answer_matches_hand_calculation(ex):
    # 사례 1(9000101): 지급액 100+200+300+400 = 1000 (실제 DB 가용 범위 2018-07~2020-06 완전 포함)
    r = run(
        make_ir(9000101, ["paid_amount_sum"], start="2018-07", end="2020-06"),
        SCOPE,
        executor=ex,
    )
    assert r.status == EngineStatus.EXECUTED and r.empty_reason is None
    assert r.columns == ["paid_amount_sum"] and r.rows == [[1000]] and r.row_count == 1
    assert r.scope == {"대상": "9000101"} and r.elapsed_ms is not None
    assert "요청 기간 중 데이터가 있는 구간만 집계" not in r.applied_rules
    assert {v["result"] for v in r.validation} == {"통과"}


def test_grouped_answer_and_determinism(ex):
    # 사례 1: 지급월 201910 = 600, 201911 = 400
    ir = make_ir(
        9000101, ["paid_amount_sum"], date_type="payment_month", group_by=["payment_month"]
    )
    r1 = run(ir, SCOPE, executor=ex)
    r2 = run(ir, SCOPE, executor=ex)
    assert r1.rows == [["201910", 600], ["201911", 400]]
    assert r1.model_dump(exclude={"elapsed_ms"}) == r2.model_dump(exclude={"elapsed_ms"})


def test_no_match_zero_rows(ex):
    # 사례 7-1(9000701): 이 기간(2019-02~2019-04)에는 사고 없음 -> 그룹 결과 0행
    r = run(
        make_ir(9000701, ["accident_count"], start="2019-02", end="2019-04",
                group_by=["accident_month"]),
        SCOPE,
        executor=ex,
    )  # fmt: skip
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [] and r.row_count == 0


def test_no_match_aggregate_paid_sum_is_null(ex):
    # 사례 5: 9000503 은 피보험자로는 사고가 없다 -> DB 가 0줄 -> 지급액 합계는 비움(None)
    r = run(make_ir(9000503, ["paid_amount_sum"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [[None]]
    assert "조건에 맞는 행이 없어 합계를 비워 둠" in r.applied_rules
    assert "조건에 맞는 행이 없어 0으로 표시" not in r.applied_rules


def test_no_match_aggregate_count_is_zero(ex):
    # 건수 지표는 기록이 없으면 0 으로 채운다
    r = run(make_ir(9000503, ["accident_count"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [[0]]
    assert "조건에 맞는 행이 없어 0으로 표시" in r.applied_rules


def _find_subject(ex, sql: str) -> int:
    with ex.session() as sess:
        out = sess.execute(sql, [])
    assert out.rows, "사례 데이터에서 대상자를 찾지 못했다"
    return int(out.rows[0][0])


def test_no_payment_records_is_no_match(ex):
    # 피보험자로 낸 사고가 없는 대상자 -> 지급 기록 0개
    sn = _find_subject(
        ex,
        "SELECT v.join_sn FROM sdb1_i_pt_vctm v WHERE v.join_sn_typ = '1' AND NOT EXISTS ("
        "SELECT 1 FROM sdb1_i_pt_accd a WHERE a.join_sn = v.join_sn AND a.join_sn_typ = '1') "
        "ORDER BY v.join_sn LIMIT 1",
    )
    r = run(make_ir(sn, ["paid_amount_sum"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason == EmptyReason.NO_MATCH
    assert r.rows == [[None]]
    assert "조건에 맞는 행이 없어 합계를 비워 둠" in r.applied_rules


def test_payment_records_with_zero_sum_is_real_zero(ex):
    # 지급 기록은 있고 지급액 합계가 0인 대상자(피보험자) -> 실제 0, 기록 없음 아님
    sn = _find_subject(
        ex,
        "SELECT a.join_sn FROM sdb1_i_pt_accd a JOIN sdb1_i_pt_pmntdtl p "
        "ON p.accd_sn = a.accd_sn AND p.req_sn = a.req_sn WHERE a.join_sn_typ = '1' "
        "GROUP BY a.join_sn HAVING SUM(p.pmnt_amt) = 0 ORDER BY a.join_sn LIMIT 1",
    )
    r = run(make_ir(sn, ["paid_amount_sum"]), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.empty_reason is None
    assert r.columns == ["paid_amount_sum"] and r.rows == [[0]]
    assert "조건에 맞는 행이 없어 0으로 표시" not in r.applied_rules


def test_out_of_range_abstains(ex):
    r = run(make_ir(9000101, ["claim_count"], start="2030-01", end="2030-12"), SCOPE, executor=ex)
    assert (r.status, r.reason_code) == (EngineStatus.ABSTAIN, "ABSTAIN_OUT_OF_RANGE")
    assert r.empty_reason == EmptyReason.NO_DATA_IN_RANGE and r.rows == []
    assert r.scope == {"대상": "9000101", "데이터 제공 범위": "2018-07~2020-06"}
    r = run(
        make_ir(9000101, ["paid_amount_sum"], date_type="payment_month", start="2030-01",
                end="2030-12"),
        SCOPE,
        executor=ex,
    )  # fmt: skip
    assert r.reason_code == "ABSTAIN_OUT_OF_RANGE"
    assert r.scope == {"대상": "9000101", "데이터 제공 범위": "2018-07~2020-06"}


def test_partial_range_runs_with_rule(ex):
    r = run(make_ir(9000101, ["claim_count"], start="2000-01", end="2020-06"), SCOPE, executor=ex)
    assert r.status == EngineStatus.EXECUTED and r.rows == [[1]]
    assert "요청 기간 중 데이터가 있는 구간만 집계" in r.applied_rules
    assert r.scope == {
        "대상": "9000101",
        "데이터 제공 범위": "2018-07~2020-06",
        "실제 반영 기간": "2018-07~2020-06",
    }
    # 1개월 드리프트(2018-06~2020-06 vs 실DB 2018-07~2020-06)도 부분 집계 메타를 기록
    drift = run(
        make_ir(9000101, ["paid_amount_sum"], start="2018-06", end="2020-06"),
        SCOPE,
        executor=ex,
    )
    assert drift.status == EngineStatus.EXECUTED and drift.rows == [[1000]]
    assert "요청 기간 중 데이터가 있는 구간만 집계" in drift.applied_rules
    assert drift.scope == {
        "대상": "9000101",
        "데이터 제공 범위": "2018-07~2020-06",
        "실제 반영 기간": "2018-07~2020-06",
    }


def test_scope_violation_blocks(ex):
    r = run(make_ir(9000101, ["claim_count"]), Scope(allowed_join_sns=frozenset({1})), executor=ex)
    assert (r.status, r.reason_code) == (EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION")
    assert r.rows == [] and r.sql is None


def test_missing_period_clarifies(ex):
    r = run(make_ir(9000101, ["claim_count"], period=False), SCOPE, executor=ex)
    assert (r.status, r.reason_code) == (EngineStatus.CLARIFY, "CLARIFY_NO_DATE_TYPE")


def test_timeout_raises_engine_error(db_settings, schema):
    class SlowExecutor(PostgresExecutor):
        @contextmanager
        def session(self):  # 테스트에서만: 본 조회를 느린 쿼리로 바꿔 시간 제한을 건다
            with super().session() as s:
                real = s.execute
                s.execute = lambda sql, params: real("SELECT pg_sleep(5)", [])
                yield s

    slow = SlowExecutor(
        _connector(db_settings, "READONLY", schema), timeout_seconds=0.3, max_rows=100
    )
    with pytest.raises(EngineError) as e:
        run(make_ir(9000101, ["claim_count"]), SCOPE, executor=slow)
    assert e.value.reason_code == "ENGINE_TIMEOUT"
    with pytest.raises(ExecutionTimeout):
        PostgresExecutor.execute(slow, "SELECT pg_sleep(5)", [])


def test_row_limit_truncates(db_settings, schema):
    small = PostgresExecutor(
        _connector(db_settings, "READONLY", schema), timeout_seconds=10, max_rows=2
    )
    # 사례 7-1(9000701): 사고월 5개 -> 2행만, truncated
    r = run(
        make_ir(9000701, ["accident_count"], group_by=["accident_month"]), SCOPE, executor=small
    )
    assert r.status == EngineStatus.EXECUTED and r.truncated and r.row_count == 2
    assert r.rows == [["201807", 1], ["201810", 1]]
    # 정확히 상한만큼이면 truncated 아님
    r = run(make_ir(9000701, ["accident_count"], group_by=["accident_month"],
                    start="2018-07", end="2018-10"), SCOPE, executor=small)  # fmt: skip
    assert r.row_count == 2 and not r.truncated


def test_write_rejected_in_read_only_transaction(db_settings, schema, admin_conn):
    # 쓰기 권한이 있는 관리자 접속을 끼워도 실행기가 READ ONLY 트랜잭션을 강제해 거부한다.
    adm = PostgresExecutor(
        _connector(db_settings, "ADMIN", schema), timeout_seconds=10, max_rows=100
    )
    before = admin_conn.execute("SELECT count(*) FROM sdb1_i_pt_vctm").fetchone()
    with pytest.raises(EngineError) as e:
        adm.execute("DELETE FROM sdb1_i_pt_vctm", [])
    assert e.value.reason_code == "ENGINE_DB_ERROR"
    assert admin_conn.execute("SELECT count(*) FROM sdb1_i_pt_vctm").fetchone() == before


def test_write_rejected_even_with_autocommit_connection(db_settings, schema, admin_conn):
    # autocommit=True 로 만든 관리자 연결을 끼워도 실행기가 autocommit 을 꺼서 쓰기를 거부한다.
    info = psycopg.conninfo.make_conninfo(
        host=db_settings["POSTGRES_HOST"],
        port=db_settings["POSTGRES_PORT"],
        dbname=db_settings["POSTGRES_DB"],
        user=db_settings["POSTGRES_ADMIN_USER"],
        password=db_settings["POSTGRES_ADMIN_PASSWORD"],
        connect_timeout=3,
        options=f"-c search_path={schema}",
    )
    adm = PostgresExecutor(
        lambda: psycopg.connect(info, autocommit=True), timeout_seconds=10, max_rows=100
    )
    before = admin_conn.execute("SELECT count(*) FROM sdb1_i_pt_vctm").fetchone()
    with pytest.raises(EngineError) as e:
        adm.execute("DELETE FROM sdb1_i_pt_vctm", [])
    assert e.value.reason_code == "ENGINE_DB_ERROR"
    assert admin_conn.execute("SELECT count(*) FROM sdb1_i_pt_vctm").fetchone() == before


def test_timeout_during_fetch_also_becomes_execution_timeout(db_settings, schema):
    # 서버 측 커서는 실행이 아니라 가져오는 시점에 시간 초과가 날 수 있다. 어느 쪽이든 변환된다.
    ex = PostgresExecutor(
        _connector(db_settings, "READONLY", schema), timeout_seconds=0.3, max_rows=100
    )
    with pytest.raises(ExecutionTimeout):
        ex.execute("SELECT pg_sleep(5)", [])
    with pytest.raises(ExecutionTimeout):
        ex.execute("SELECT g, pg_sleep(0.2) FROM generate_series(1, 20) g", [])


def test_connection_failure_raises_engine_error():
    def bad():
        return psycopg.connect("host=127.0.0.1 port=1 dbname=x user=u connect_timeout=1")

    with pytest.raises(EngineError) as e:
        PostgresExecutor(bad, timeout_seconds=1, max_rows=10).execute("SELECT 1", [])
    assert e.value.reason_code == "ENGINE_DB_UNAVAILABLE" and "127.0.0.1" not in e.value.message


# --- 데이터 기간을 기억하지 않는다: 같은 실행기로 DB를 바꿔 가며 연속 질문 (이슈 #35) ---


def _q(ex, start, end):
    return run(make_ir(9000101, ["claim_count"], start=start, end=end), SCOPE, executor=ex)


def test_range_shrinks_after_reload_abstains(ex, admin_conn):
    first = _q(ex, "2020-01", "2020-06")  # 기간을 읽게 한다 (데이터는 2018-07 ~ 2020-06)
    assert first.status == EngineStatus.EXECUTED
    # 재적재로 데이터가 앞쪽 한 달로 줄어든 상황
    admin_conn.execute("UPDATE sdb1_i_pt_accd SET accd_dt = '201807'")
    r = _q(ex, "2020-01", "2020-06")
    assert (r.status, r.reason_code) == (EngineStatus.ABSTAIN, "ABSTAIN_OUT_OF_RANGE")
    assert r.empty_reason == EmptyReason.NO_DATA_IN_RANGE and r.rows == []


def test_range_grows_after_reload_executes(ex, admin_conn):
    r = _q(ex, "2022-01", "2022-12")
    assert r.reason_code == "ABSTAIN_OUT_OF_RANGE"
    admin_conn.execute(
        "UPDATE sdb1_i_pt_accd SET accd_dt = '202206' "
        "WHERE accd_sn = (SELECT max(accd_sn) FROM sdb1_i_pt_accd)"
    )
    r = _q(ex, "2022-01", "2022-12")
    assert r.status == EngineStatus.EXECUTED and r.reason_code is None


def test_empty_table_then_loaded(ex, admin_conn, processed):
    tables = ", ".join(t.name for t in TABLES)
    admin_conn.execute(f"TRUNCATE {tables}")
    r = _q(ex, "2019-01", "2019-12")
    assert (r.status, r.empty_reason) == (EngineStatus.ABSTAIN, EmptyReason.NO_DATA_IN_RANGE)
    _load(admin_conn, processed)
    r = _q(ex, "2018-06", "2020-06")
    assert r.status == EngineStatus.EXECUTED and r.rows == [[1]]


def test_session_is_repeatable_read_and_read_only(ex):
    with ex.session() as s:
        s.data_range("sdb1_i_pt_accd", "accd_dt")
        iso = s.execute("SELECT current_setting('transaction_isolation')", []).rows
        ro = s.execute("SELECT current_setting('transaction_read_only')", []).rows
    assert iso == [("repeatable read",)] and ro == [("on",)]


def test_range_and_query_use_same_snapshot(ex, admin_conn):
    # 세션 도중 다른 연결이 데이터를 바꿔도, 이 세션은 처음 본 모습 그대로 본다.
    with ex.session() as s:
        before = s.data_range("sdb1_i_pt_accd", "accd_dt")
        admin_conn.execute("UPDATE sdb1_i_pt_accd SET accd_dt = '209912'")
        assert s.data_range("sdb1_i_pt_accd", "accd_dt") == before
    with ex.session() as s:
        assert s.data_range("sdb1_i_pt_accd", "accd_dt") == ("209912", "209912")
