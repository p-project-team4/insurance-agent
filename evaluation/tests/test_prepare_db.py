"""평가용 DB 준비에서 '무엇을 할지' 정하는 부분과 B0 실행 조건 확인을 본다.

@pytest.mark.db가 붙은 테스트만 DB를 쓴다. DB를 바꾸는 테스트는 저장하지 않고 되돌린다.
"""

from dataclasses import replace
from types import SimpleNamespace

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


# ---------------------------------------------------------------- B0 실행 조건 (DB 없이)

_T1 = SimpleNamespace(name="t1", db_column_names=("row_id", "a"))
_T2 = SimpleNamespace(name="t2", db_column_names=("row_id", "b"))
_TABLES = (_T1, _T2)


def _facts(**changes) -> prepare_db.DbFacts:
    """조건에 맞는 DB와 계정. changes로 한 가지씩 바꾼다."""
    clean = prepare_db.DbFacts(
        schema="public",
        superuser=False,
        member_of=frozenset(),
        can_write=False,
        relations=frozenset({"public.t1", "public.t2"}),
        columns={"t1": frozenset({"row_id", "a"}), "t2": frozenset({"row_id", "b"})},
        functions=frozenset(),
    )
    return replace(clean, **changes)


def test_a_read_only_account_on_a_db_with_only_the_scenario_tables_has_no_problem() -> None:
    assert prepare_db.structure_problems(_facts(), _TABLES) == []


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"superuser": True}, "슈퍼유저"),
        (
            {"member_of": frozenset({"pg_read_all_data"})},
            "다른 역할에 속해 있습니다: pg_read_all_data",
        ),
        ({"can_write": True}, "쓰기 권한"),
        # 사례 테이블 말고 다른 것이 DB에 있다 (같은 스키마, 다른 스키마)
        (
            {"relations": frozenset({"public.t1", "public.t2", "public.other"})},
            "사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: public.other",
        ),
        (
            {"relations": frozenset({"public.t1", "public.t2", "audit.log"})},
            "사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: audit.log",
        ),
        ({"relations": frozenset({"public.t1"})}, "사례 테이블이 DB에 없습니다: public.t2"),
        # 사례 테이블에 정의에 없는 열이 있다, 정의에 있는 열이 없다
        (
            {
                "columns": {
                    "t1": frozenset({"row_id", "a", "memo"}),
                    "t2": frozenset({"row_id", "b"}),
                }
            },
            "사례 테이블의 열이 정의와 다릅니다: t1",
        ),
        (
            {"columns": {"t1": frozenset({"row_id", "a"}), "t2": frozenset({"row_id"})}},
            "사례 테이블의 열이 정의와 다릅니다: t2",
        ),
        (
            {"functions": frozenset({"public.read_all"})},
            "DB에 사용자 정의 함수가 있습니다: public.read_all",
        ),
    ],
)
def test_anything_beyond_the_scenario_tables_is_a_problem(changes, problem) -> None:
    problems = prepare_db.structure_problems(_facts(**changes), _TABLES)

    assert len(problems) == 1 and problem in problems[0]


def test_the_scenario_tables_are_looked_for_in_the_current_schema() -> None:
    # 사례 테이블이 다른 스키마에 있으면, 있어야 할 곳에는 없고 다른 곳에 있는 것으로 본다.
    problems = prepare_db.structure_problems(_facts(schema="eval"), _TABLES)

    assert any("사례 테이블이 아닌" in p for p in problems)
    assert any("사례 테이블이 DB에 없습니다: eval.t1, eval.t2" in p for p in problems)


def test_long_lists_of_names_are_cut() -> None:
    relations = frozenset({"public.t1", "public.t2"} | {f"public.x{i}" for i in range(7)})

    (problem,) = prepare_db.structure_problems(_facts(relations=relations), _TABLES)

    assert problem.endswith("public.x0, public.x1, public.x2, public.x3, public.x4 외 2개")


class _FakeConnection:
    def __init__(self, identity, fails: bool = False) -> None:
        self.identity, self.fails = identity, fails
        self.closed = self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def _fake_checks(monkeypatch, problems) -> None:
    def identity(conn):
        if conn.fails:
            raise RuntimeError("확인 조회 실패")
        return conn.identity

    monkeypatch.setattr(prepare_db, "boundary_problems", lambda conn: list(problems))
    monkeypatch.setattr(prepare_db, "db_identity", identity)


def test_verified_connect_refuses_before_anything_runs(monkeypatch) -> None:
    _fake_checks(
        monkeypatch, ["계정에 쓰기 권한이 있습니다.", "DB에 사용자 정의 함수가 있습니다: public.f"]
    )
    opened = [_FakeConnection("평가용 DB")]

    with pytest.raises(prepare_db.NotScenarioData) as refused:
        prepare_db.verified_connect(lambda: opened[0])

    message = str(refused.value)
    assert "- 계정에 쓰기 권한이 있습니다." in message and "- DB에 사용자 정의 함수" in message
    assert "B0를 실행하지 않습니다" in message and "prepare_db" in message
    assert opened[0].closed


def test_verified_connect_only_hands_out_connections_to_the_checked_db(monkeypatch) -> None:
    _fake_checks(monkeypatch, [])
    connections = [
        _FakeConnection("평가용 DB"),  # 확인
        _FakeConnection("평가용 DB"),  # 같은 곳
        _FakeConnection("다른 DB"),  # 다른 곳
        _FakeConnection("평가용 DB", fails=True),  # 어디인지 확인하지 못함
    ]
    waiting = iter(connections)

    connect = prepare_db.verified_connect(lambda: next(waiting))

    assert connections[0].closed  # 확인에 쓴 연결은 닫는다
    same = connect()
    # 확인하느라 시작된 트랜잭션을 끝낸 채로 넘긴다 (실행기가 READ ONLY 트랜잭션을 새로 시작한다)
    assert same is connections[1] and same.rolled_back and not same.closed
    with pytest.raises(prepare_db.NotScenarioData, match="확인한 DB"):
        connect()
    assert connections[2].closed
    with pytest.raises(RuntimeError, match="확인 조회 실패"):
        connect()
    assert connections[3].closed


@pytest.mark.parametrize(
    ("problems", "printed"),
    [
        ([], ["B0 실행 조건에 맞습니다"]),
        (
            ["사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: public.other"],
            [
                "B0 실행 조건에 맞지 않습니다. B1, B2는 실행할 수 있습니다.",
                "  - 사례 테이블이 아닌",
            ],
        ),
    ],
)
def test_prepare_db_reports_whether_b0_can_run(monkeypatch, capsys, problems, printed) -> None:
    psycopg = pytest.importorskip("psycopg")
    from eval_harness import gold

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            pass

    monkeypatch.setattr(gold, "dsn_from_env", lambda: "dsn")
    monkeypatch.setattr(psycopg, "connect", lambda dsn: Connection())
    monkeypatch.setattr(prepare_db, "boundary_problems", lambda conn: problems)

    prepare_db.report_b0_readiness()

    out = capsys.readouterr().out
    assert all(line in out for line in printed)


def test_prepare_db_says_so_when_it_cannot_check_b0(monkeypatch, capsys) -> None:
    pytest.importorskip("psycopg")
    from eval_harness import gold

    def no_password():
        raise ValueError("POSTGRES_READONLY_PASSWORD=비밀값 이 필요합니다")

    monkeypatch.setattr(gold, "dsn_from_env", no_password)

    prepare_db.report_b0_readiness()

    out = capsys.readouterr().out
    assert "B0 실행 조건을 확인하지 못했습니다 (ValueError)" in out and "비밀값" not in out


# ---------------------------------------------------------------- B0 실행 조건 (DB에서)


@pytest.mark.db
def test_the_read_only_account_passes_the_boundary_check_on_the_eval_db() -> None:
    """B0가 쓰는 읽기 전용 계정으로 확인한다. 사례 테이블이 안 보이는 연결은 통과하지 못한다."""
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("nl2sql_core")
    from eval_harness.gold import dsn_from_env

    try:
        conn = psycopg.connect(dsn_from_env())
    except (ValueError, psycopg.OperationalError) as error:
        pytest.skip(f"평가용 DB에 접속할 수 없습니다 ({type(error).__name__})")
    with conn:
        problems = prepare_db.boundary_problems(conn)
        if problems:
            pytest.skip(
                f"평가용 DB가 B0 실행 조건에 맞지 않습니다 ({len(problems)}가지, prepare_db로 확인)"
            )
        database, user, session_user, port, started = prepare_db.db_identity(conn)
        assert database and user == session_user and port and started
        conn.execute("SET search_path TO pg_catalog")  # 이 연결에서만 사례 테이블이 안 보이게 한다
        assert prepare_db.boundary_problems(conn)
        assert not prepare_db.matches_scenario_data(conn)


@pytest.mark.db
@pytest.mark.parametrize(
    ("statements", "problem"),
    [
        (
            ["CREATE TABLE eval_boundary_other (x int)"],
            "사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: public.eval_boundary_other",
        ),
        (
            ["CREATE VIEW eval_boundary_view AS SELECT 1 AS x"],
            "사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: public.eval_boundary_view",
        ),
        (
            [
                "CREATE SCHEMA eval_boundary_schema",
                "CREATE TABLE eval_boundary_schema.other (x int)",
            ],
            "사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: eval_boundary_schema.other",
        ),
        (
            ["ALTER TABLE sdb1_i_pt_accd ADD COLUMN eval_boundary_memo text"],
            "사례 테이블의 열이 정의와 다릅니다: sdb1_i_pt_accd",
        ),
        (
            ["CREATE FUNCTION eval_boundary_fn() RETURNS int LANGUAGE sql AS 'SELECT 1'"],
            "DB에 사용자 정의 함수가 있습니다: public.eval_boundary_fn",
        ),
    ],
)
def test_extra_objects_in_the_eval_db_are_found(statements, problem) -> None:
    """평가용 DB에 다른 테이블·뷰·열·함수를 만들면 찾아낸다. 만든 것은 저장하지 않고 되돌린다."""
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("nl2sql_core")
    from nl2sql_core.config import Settings
    from nl2sql_core.data.schema import TABLES

    def structure(conn) -> list[str]:
        return prepare_db.structure_problems(prepare_db.read_db_facts(conn, TABLES), TABLES)

    try:
        dsn = Settings(_env_file=prepare_db.AGENT / ".env").admin_dsn()
        conn = psycopg.connect(dsn, connect_timeout=5)
    except Exception as error:  # noqa: BLE001  설정이나 접속이 안 되면 건너뛴다
        pytest.skip(f"평가용 DB에 관리자 계정으로 접속할 수 없습니다 ({type(error).__name__})")
    with conn:
        # 관리자 계정이라 계정에 관한 문제는 원래 나온다. DB에 있는 것에 관한 문제만 본다.
        before = structure(conn)
        if any("사례 테이블" in p or "함수" in p for p in before):
            conn.rollback()
            pytest.skip("평가용 DB에 사례 테이블만 있는 상태가 아닙니다 (prepare_db로 확인)")
        try:
            for statement in statements:
                conn.execute(statement)
            found = structure(conn)
        finally:
            conn.rollback()  # 만든 것을 저장하지 않는다
        assert problem in found
        assert structure(conn) == before
