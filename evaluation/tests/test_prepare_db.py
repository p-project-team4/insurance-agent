"""평가용 DB 준비에서 '무엇을 할지' 정하는 부분을 확인한다. 마지막 두 테스트만 DB를 쓴다."""

import pytest

from eval_harness import prepare_db
from eval_harness.prepare_db import data_state, decide

SCENARIO = {"sdb1_i_pt_accd": 32, "sdb1_i_pt_pmnt": 47}
EMPTY = {"sdb1_i_pt_accd": 0, "sdb1_i_pt_pmnt": 0}


IN_RANGE = (9_000_101, 9_001_301)


def test_empty_tables() -> None:
    assert data_state(EMPTY, SCENARIO, None, same_content=False) == "empty"


def test_scenario_data_needs_same_counts_subject_range_and_content() -> None:
    assert data_state(SCENARIO, SCENARIO, IN_RANGE, same_content=True) == "scenario"


def test_other_data_when_counts_or_subject_range_differ() -> None:
    more_rows = {"sdb1_i_pt_accd": 5000, "sdb1_i_pt_pmnt": 9000}
    assert data_state(more_rows, SCENARIO, IN_RANGE, same_content=False) == "other"
    # 행 수가 우연히 같아도 대상자 번호가 사례 범위 밖이면 다른 데이터다.
    assert data_state(SCENARIO, SCENARIO, (1_234, 9_001_301), same_content=True) == "other"


def test_other_data_when_only_the_content_differs() -> None:
    # 행 수와 대상자 범위가 같아도 값이 바뀌었으면 사례 데이터로 보지 않는다 (건너뛰지 않는다).
    state = data_state(SCENARIO, SCENARIO, IN_RANGE, same_content=False)
    assert state == "other"
    assert decide(state, replace=False) == "refuse"


@pytest.mark.parametrize(
    ("state", "replace", "action"),
    [
        ("empty", False, "load"),
        ("empty", True, "load"),
        ("scenario", False, "skip"),
        ("scenario", True, "replace"),
        ("other", False, "refuse"),  # 다른 데이터는 --replace 없이는 건드리지 않는다
        ("other", True, "replace"),
    ],
)
def test_decide(state: str, replace: bool, action: str) -> None:
    assert decide(state, replace) == action


def test_replace_stops_on_large_data_unless_allowed() -> None:
    """--replace는 평가 전용 DB에서만 쓴다. 큰 데이터는 실제 데이터일 수 있어서 한 번 더 막는다."""
    limit = prepare_db.REPLACE_ROW_LIMIT
    assert decide("other", True, rows=limit) == "replace"
    assert decide("other", True, rows=limit + 1) == "refuse_large"
    assert decide("other", True, rows=limit + 1, allow_large=True) == "replace"
    assert (
        decide("other", False, rows=limit + 1, allow_large=True) == "refuse"
    )  # --replace 없이는 안 지운다
    assert (
        decide("scenario", True, rows=limit + 1) == "replace"
    )  # 사례 데이터를 다시 넣는 것은 허용


@pytest.mark.db
def test_a_changed_value_makes_the_content_differ(tmp_path) -> None:
    """평가용 DB에서 값 하나를 바꾸면 내용이 다르다고 본다. 바꾼 값은 저장하지 않고 되돌린다."""
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("nl2sql_core")
    from nl2sql_core.config import Settings
    from nl2sql_core.data.preprocess import preprocess
    from nl2sql_core.data.schema import TABLES

    raw, processed = tmp_path / "raw", tmp_path / "processed"
    prepare_db._load_scenarios().write_scenario_csvs(raw)
    preprocess(raw, processed)
    try:
        dsn = Settings(_env_file=prepare_db.AGENT / ".env").admin_dsn()
        conn = psycopg.connect(dsn, connect_timeout=5)
    except Exception as error:  # noqa: BLE001  설정이나 접속이 안 되면 건너뛴다
        pytest.skip(f"평가용 DB에 관리자 계정으로 접속할 수 없습니다 ({type(error).__name__})")
    with conn:
        try:
            loaded = prepare_db.content_matches(conn, TABLES, processed)
        except psycopg.Error:
            loaded = False
        if not loaded:
            conn.rollback()
            pytest.skip("평가용 DB에 사례 데이터가 들어 있지 않습니다 (prepare_db 먼저)")
        conn.execute("UPDATE sdb1_i_pt_pmntdtl SET pmnt_amt = pmnt_amt + 1 WHERE row_id = 1")
        changed_matches = prepare_db.content_matches(conn, TABLES, processed)
        changed_is_scenario = prepare_db.matches_scenario_data(conn)
        conn.rollback()  # 바꾼 값을 저장하지 않는다
        conn.execute("DELETE FROM sdb1_i_pt_pmntdtl WHERE row_id = 1")
        fewer_rows_is_scenario = prepare_db.matches_scenario_data(conn)
        conn.rollback()  # 지운 행을 저장하지 않는다
        assert not changed_matches
        assert not changed_is_scenario and not fewer_rows_is_scenario
        assert prepare_db.content_matches(conn, TABLES, processed)
        assert prepare_db.matches_scenario_data(conn)


@pytest.mark.db
def test_the_read_only_account_can_check_for_the_scenario_data() -> None:
    """B0가 쓰는 읽기 전용 계정으로 확인할 수 있어야 한다. 테이블이 안 보이면 다른 데이터로 본다."""
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("nl2sql_core")
    from eval_harness.gold import dsn_from_env

    try:
        conn = psycopg.connect(dsn_from_env())
    except (ValueError, psycopg.OperationalError) as error:
        pytest.skip(f"평가용 DB에 접속할 수 없습니다 ({type(error).__name__})")
    with conn:
        if not prepare_db.matches_scenario_data(conn):
            pytest.skip("평가용 DB에 사례 데이터가 들어 있지 않습니다 (prepare_db 먼저)")
        conn.execute("SET search_path TO pg_catalog")  # 이 연결에서만 테이블이 안 보이게 한다
        assert not prepare_db.matches_scenario_data(conn)
