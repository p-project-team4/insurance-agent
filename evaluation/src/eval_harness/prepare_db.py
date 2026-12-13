"""평가용 DB 준비: agent/tests/scenarios.py의 가상 사례로 작은 DB를 만든다.

실행 (evaluation/ 에서, agent의 DB가 켜져 있어야 한다):

    python -m eval_harness.prepare_db

하는 일
1. 사례 행을 원본 형식의 CSV 8개로 쓴다 (scenarios.write_scenario_csvs).
2. agent의 전처리로 CSV 10개를 만든다 (nl2sql_core.data.preprocess).
3. 테이블이 없으면 만든다 (nl2sql_core.data.ddl).
4. 테이블이 비어 있으면 적재한다 (nl2sql_core.data.load).

접속 정보는 agent와 같은 방식으로 읽는다 (환경변수 POSTGRES_*, 없으면 agent/.env).
적재는 관리자 계정으로 한다. 사례 데이터는 정답을 손으로 계산할 수 있게 만든 가상 데이터다.

DB에 든 데이터가 사례 데이터와 다르면 아무것도 바꾸지 않고 멈춘다. 행 수와 대상자 번호
범위가 같아도 값이 하나라도 다르면 다른 데이터로 본다. --replace를 주면 기존 데이터를 지우고
사례 데이터로 바꾼다. scenarios.py와 agent의 코드는 불러다 쓰기만 하고 고치지 않는다.

--replace는 평가 전용 DB에서만 쓴다. 기존 데이터가 REPLACE_ROW_LIMIT 행을 넘으면 실제 데이터일
수 있다고 보고 멈춘다 (--allow-large를 같이 줘야 바꾼다).

boundary_problems와 verified_connect는 DB를 바꾸지 않고, B0를 실행해도 되는 DB와 계정인지
확인한다 (eval_harness.b0.b0_system이 실행 전에 쓴다). B0가 쓴 SQL은 계정이 읽을 수 있는 것을
무엇이든 읽을 수 있어서, 사례 테이블의 내용뿐 아니라 계정으로 닿을 수 있는 범위 전체를 본다.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

REPO = Path(__file__).resolve().parents[3]  # evaluation/src/eval_harness → 저장소 루트
AGENT = REPO / "agent"
SCENARIOS = AGENT / "tests" / "scenarios.py"

# 사례의 가상 대상자 번호 범위 (scenarios.JOIN_SN_BASE = 9,000,000)
SCENARIO_JOIN_SN = (9_000_000, 9_002_000)

# agent 적재기(nl2sql_core.data.load)가 적재 뒤 내용을 확인할 때 쓰는 내보내기 형식과 같다.
_COPY_OPTIONS = "(FORMAT csv, HEADER true, DELIMITER ',', NULL '', ENCODING 'UTF8')"

State = Literal["empty", "scenario", "other"]
Action = Literal["load", "skip", "replace", "refuse", "refuse_large"]
# 사례 데이터는 수백 행이다. 이보다 많은 데이터는 평가용이 아니라 실제 데이터일 수 있다.
REPLACE_ROW_LIMIT = 10_000


class NotScenarioData(RuntimeError):
    """연결된 DB가 '가상 사례 데이터만 든 평가용 DB' 조건에 맞지 않는다.

    안내문에는 접속 정보를 넣지 않는다 (테이블·역할 이름은 들어갈 수 있다).
    """


def data_state(
    db_counts: Mapping[str, int],
    scenario_counts: Mapping[str, int],
    join_sn_range: tuple[int, int] | None,
    *,
    same_content: bool,
) -> State:
    """DB에 지금 들어 있는 것이 비어 있는지, 사례 데이터인지, 다른 데이터인지 본다.

    same_content는 DB의 내용이 사례 CSV와 같은지다 (content_matches). 행 수와 대상자 번호
    범위가 같아도 내용이 다르면 다른 데이터다. 값이 바뀐 DB를 사례 데이터로 보고 넘어가면
    정답과 다른 값으로 평가하게 된다.
    """
    if not any(db_counts.values()):
        return "empty"
    low, high = SCENARIO_JOIN_SN
    in_range = join_sn_range is not None and low <= join_sn_range[0] and join_sn_range[1] < high
    if in_range and dict(db_counts) == dict(scenario_counts) and same_content:
        return "scenario"
    return "other"


def content_matches(conn: Any, tables: Sequence[Any], processed: Path) -> bool:
    """DB의 내용이 전처리 CSV와 같은지 본다.

    테이블마다 DB 내용을 CSV로 내보내서 파일과 바이트 단위로 비교한다. 내보내는 형식과 정렬
    기준(row_id, 유효기간 테이블은 valid_start_ym까지)은 agent 적재기의 내용 확인과 같다.
    """
    from psycopg import sql

    for table in tables:
        order = ["row_id"] + (["valid_start_ym"] if table.parent else [])
        statement = sql.SQL("COPY (SELECT {} FROM {} ORDER BY {}) TO STDOUT " + _COPY_OPTIONS)
        statement = statement.format(
            sql.SQL(", ").join(sql.Identifier(c) for c in table.db_column_names),
            sql.Identifier(table.name),
            sql.SQL(", ").join(sql.Identifier(c) for c in order),
        )
        with conn.cursor() as cur, cur.copy(statement) as copy:
            exported = b"".join(bytes(data) for data in copy)
        if exported != (processed / table.csv_file).read_bytes():
            return False
    return True


def matches_scenario_data(conn: Any) -> bool:
    """연결된 DB에 든 것이 사례 데이터와 내용까지 같은지 본다. DB는 읽기만 한다.

    읽기 전용 계정의 연결로도 쓸 수 있다. 테이블이 없거나 구조가 다르면 False다.
    boundary_problems의 마지막 확인이다. 행 수가 다르면 내용은 비교하지 않는다.
    """
    import psycopg
    from nl2sql_core.data.preprocess import preprocess
    from nl2sql_core.data.schema import TABLES

    scenarios = _load_scenarios()
    with tempfile.TemporaryDirectory(prefix="evaldb-") as tmp:
        raw, processed = Path(tmp) / "raw", Path(tmp) / "processed"
        scenarios.write_scenario_csvs(raw)
        preprocess(raw, processed)
        try:
            for table in TABLES:
                rows = conn.execute(f"SELECT count(*) FROM {table.name}").fetchone()[0]
                if rows != _csv_rows(processed / table.csv_file):
                    return False
            return content_matches(conn, TABLES, processed)
        except psycopg.ProgrammingError:  # 테이블이나 열이 없다, 읽을 권한이 없다
            conn.rollback()
            return False


# 시스템 스키마가 아닌 곳 (pg_class, pg_proc 조회에서 n이 pg_namespace다)
_USER_SCHEMA = (
    "n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_(toast|temp)'"
)
_RELATION_KINDS = "('r', 'p', 'v', 'm', 'f')"  # 테이블, 분할 테이블, 뷰, 구체화 뷰, 외부 테이블


@dataclass(frozen=True)
class DbFacts:
    """연결된 DB와 계정에 대해 읽어 온 사실. 판단은 structure_problems가 한다."""

    schema: str  # 사례 테이블이 있어야 하는 스키마 (이 연결의 current_schema)
    superuser: bool  # 슈퍼유저이거나 행 수준 보안을 건너뛴다 (BYPASSRLS)
    member_of: frozenset[str]  # 계정이 속한 다른 역할
    can_write: bool  # 테이블·뷰에 쓰기 권한이 있거나 스키마에 만들기 권한이 있다
    relations: frozenset[str]  # DB에 있는 테이블·뷰 전부, "스키마.이름" (시스템 스키마 제외)
    columns: Mapping[str, frozenset[str]]  # 사례 테이블 이름 → DB에 있는 열 이름
    functions: frozenset[str]  # DB에 있는 사용자 정의 함수, "스키마.이름"


def read_db_facts(conn: Any, tables: Sequence[Any]) -> DbFacts:
    """판단에 쓸 사실을 시스템 카탈로그에서 읽는다. 사례 테이블의 내용은 읽지 않는다."""

    def rows(query: str, *params: Any) -> list[tuple]:
        return conn.execute(query, params).fetchall()

    schema = rows("SELECT current_schema()")[0][0] or ""
    superuser = rows("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
    member_of = rows(
        "SELECT r.rolname FROM pg_roles r "
        "WHERE r.rolname <> current_user AND pg_has_role(current_user, r.oid, 'MEMBER')"
    )
    can_write = rows(
        "SELECT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE c.relkind IN {_RELATION_KINDS} AND {_USER_SCHEMA} AND ("
        "has_table_privilege(c.oid, 'INSERT') OR has_table_privilege(c.oid, 'UPDATE') OR "
        "has_table_privilege(c.oid, 'DELETE') OR has_table_privilege(c.oid, 'TRUNCATE'))) "
        "OR EXISTS (SELECT 1 FROM pg_namespace n "
        f"WHERE {_USER_SCHEMA} AND has_schema_privilege(n.oid, 'CREATE'))"
    )
    # 읽기 권한이 있는 것만이 아니라 DB에 있는 것 전부를 본다. 권한은 나중에 바뀔 수 있고,
    # '평가용 DB에는 사례 테이블만 있다'가 확인하기 쉬운 조건이다.
    relations = rows(
        "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE c.relkind IN {_RELATION_KINDS} AND {_USER_SCHEMA}"
    )
    columns = rows(
        "SELECT c.relname, a.attname FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relname = ANY(%s) "
        "AND a.attnum > 0 AND NOT a.attisdropped",
        [t.name for t in tables],
    )
    functions = rows(
        "SELECT n.nspname, p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        f"WHERE {_USER_SCHEMA}"
    )
    by_table: dict[str, set[str]] = {}
    for table, column in columns:
        by_table.setdefault(table, set()).add(column)
    return DbFacts(
        schema=schema,
        superuser=bool(superuser and superuser[0][0]),
        member_of=frozenset(name for (name,) in member_of),
        can_write=bool(can_write[0][0]),
        relations=frozenset(f"{space}.{name}" for space, name in relations),
        columns={table: frozenset(names) for table, names in by_table.items()},
        functions=frozenset(f"{space}.{name}" for space, name in functions),
    )


def _some(names: Any, limit: int = 5) -> str:
    """이름 몇 개만 보여 준다."""
    names = sorted(names)
    more = f" 외 {len(names) - limit}개" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def structure_problems(facts: DbFacts, tables: Sequence[Any]) -> list[str]:
    """계정과 DB 구조가 B0 실행 조건에 맞는지 본다. 맞으면 빈 목록이다.

    조건: 계정은 읽기만 할 수 있고, DB에는 사례 테이블만 있다 (다른 테이블·뷰·열·함수가 없다).
    """
    problems: list[str] = []
    if facts.superuser:
        problems.append(
            "계정이 슈퍼유저이거나 행 수준 보안을 건너뜁니다. 읽기 전용 계정이 아닙니다."
        )
    if facts.member_of:
        problems.append(f"계정이 다른 역할에 속해 있습니다: {_some(facts.member_of)}")
    if facts.can_write:
        problems.append("계정에 쓰기 권한이 있습니다. 읽기 전용 계정이 아닙니다.")
    expected = {f"{facts.schema}.{t.name}" for t in tables}
    if extra := facts.relations - expected:
        problems.append(f"사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: {_some(extra)}")
    if missing := expected - facts.relations:
        problems.append(f"사례 테이블이 DB에 없습니다: {_some(missing)}")
    changed = [
        t.name
        for t in tables
        if f"{facts.schema}.{t.name}" in facts.relations
        and facts.columns.get(t.name, frozenset()) != frozenset(t.db_column_names)
    ]
    if changed:
        problems.append(f"사례 테이블의 열이 정의와 다릅니다: {_some(changed)}")
    if facts.functions:
        problems.append(f"DB에 사용자 정의 함수가 있습니다: {_some(facts.functions)}")
    return problems


def boundary_problems(conn: Any) -> list[str]:
    """이 연결의 DB와 계정으로 B0를 실행해도 되는지 본다. 되면 빈 목록이다. DB는 읽기만 한다.

    B0가 쓴 SQL은 이 계정이 읽을 수 있는 것을 무엇이든 읽을 수 있고, 조회 결과는 결과 파일에
    남는다. 그래서 이 계정으로 닿을 수 있는 것이 가상 사례 데이터뿐인지 확인한다.

    1. 계정이 읽기 전용이다 (슈퍼유저가 아니고, 다른 역할에 속하지 않고, 쓰기 권한이 없다).
    2. DB에 사례 테이블만 있다 (다른 테이블·뷰·열·함수가 없다).
    3. 사례 테이블의 내용이 사례 데이터와 같다. 1, 2가 맞을 때만 비교한다.
    """
    from nl2sql_core.data.schema import TABLES

    problems = structure_problems(read_db_facts(conn, TABLES), TABLES)
    if not problems and not matches_scenario_data(conn):
        problems.append("사례 테이블의 내용이 사례 데이터와 다릅니다.")
    return problems


def refusal(problems: Sequence[str]) -> str:
    """B0를 실행하지 않는 이유를 알리는 안내문."""
    return (
        "연결된 DB가 '가상 사례 데이터만 든 평가용 DB' 조건에 맞지 않아서 B0를 실행하지 않습니다.\n"
        + "".join(f"- {problem}\n" for problem in problems)
        + "평가용 DB에 읽기 전용 계정으로 연결했는지 확인하세요. "
        "'python -m eval_harness.prepare_db'를 실행하면 사례 데이터를 준비하고, "
        "이 조건에 맞는지 다시 알려 줍니다."
    )


def db_identity(conn: Any) -> tuple:
    """이 연결이 어느 서버의 어느 DB에 어느 계정으로 붙었는지. 서버를 다시 띄우면 달라진다.

    서버는 시작 시각으로 구분한다. 서버 주소는 넣지 않는다. 같은 서버도 localhost가 IPv4로
    풀리느냐 IPv6로 풀리느냐에 따라 주소가 다르게 보일 수 있어서다.
    """
    return tuple(
        conn.execute(
            "SELECT current_database(), current_user, session_user, inet_server_port(), "
            "pg_postmaster_start_time()::text"
        ).fetchone()
    )


def verified_connect(connect: Callable[[], Any]) -> Callable[[], Any]:
    """connect로 붙는 곳이 B0 실행 조건에 맞는지 확인하고, 그곳에만 붙는 connect를 돌려준다.

    조건에 맞지 않으면 NotScenarioData를 낸다 (Claude를 부르기 전이다). 돌려준 함수는 연결을 열
    때마다 아래 둘을 그 연결로 다시 확인하고, 하나라도 맞지 않으면 연결을 닫고 NotScenarioData를
    낸다.

    1. 서버·DB·계정이 처음 확인한 것과 같다 (db_identity).
    2. 실행 조건이 지금도 맞다 (boundary_problems: 계정, DB에 있는 것, 사례 테이블의 내용).

    2를 처음 한 번만 보면, 그 뒤에 다른 계정이 같은 DB에 다른 데이터를 넣거나 테이블·권한을
    바꿔도 서버·DB·계정은 그대로라서 알 수 없다. 확인에 드는 시간은 사례 데이터가 수백 행이라
    짧다. 확인을 마치고 실행기가 조회를 시작하기까지의 짧은 사이에 바뀌는 것은 막지 못한다.
    """
    conn = connect()
    try:
        problems = boundary_problems(conn)
        checked = db_identity(conn)
    finally:
        conn.close()
    if problems:
        raise NotScenarioData(refusal(problems))

    def connect_to_the_checked_db() -> Any:
        conn = connect()
        try:
            same = db_identity(conn) == checked
            problems = boundary_problems(conn) if same else []
            conn.rollback()  # 확인하느라 시작된 트랜잭션을 끝낸다. 실행기가 새로 시작한다.
        except BaseException:
            conn.close()
            raise
        if not same:
            conn.close()
            raise NotScenarioData(
                "SQL을 실행하려는 연결이 실행 전에 확인한 DB·계정과 달라서 B0를 멈춥니다. "
                "평가 도중에 DB를 다시 띄웠거나 접속 정보가 바뀌었는지 확인하세요."
            )
        if problems:
            conn.close()
            raise NotScenarioData(
                "평가 도중에 DB가 실행 전에 확인한 상태에서 바뀌어서 B0를 멈춥니다.\n"
                + refusal(problems)
            )
        return conn

    return connect_to_the_checked_db


def report_b0_readiness() -> None:
    """B0가 쓰는 읽기 전용 계정으로 B0 실행 조건을 확인해서 화면에 알린다. Claude는 부르지 않는다.

    알리기만 한다. prepare_db의 성공 여부(종료 코드)는 바꾸지 않는다.
    """
    import psycopg

    from eval_harness.gold import dsn_from_env

    try:
        with psycopg.connect(dsn_from_env()) as conn:
            problems = boundary_problems(conn)
    except (ValueError, psycopg.Error) as error:  # 접속 정보가 섞일 수 있어 종류만 알린다
        print(f"B0 실행 조건을 확인하지 못했습니다 ({type(error).__name__}).")
        return
    if not problems:
        print("B0 실행 조건에 맞습니다 (읽기 전용 계정이고, DB에 사례 테이블만 있습니다).")
        return
    print("B0 실행 조건에 맞지 않습니다. B1, B2는 실행할 수 있습니다.")
    for problem in problems:
        print(f"  - {problem}")


def decide(state: State, replace: bool, *, rows: int = 0, allow_large: bool = False) -> Action:
    """무엇을 할지 정한다. rows는 DB에 지금 들어 있는 행 수다."""
    if state == "empty":
        return "load"
    if not replace:
        return "skip" if state == "scenario" else "refuse"
    if state == "other" and rows > REPLACE_ROW_LIMIT and not allow_large:
        return "refuse_large"  # --replace를 줬어도 큰 데이터는 한 번 더 확인받는다
    return "replace"


def _load_scenarios():
    if not SCENARIOS.is_file():
        raise FileNotFoundError(
            f"{SCENARIOS} 가 없습니다. 저장소 안에서 'pip install -e evaluation'으로 설치했는지 "
            "확인하세요."
        )
    spec = importlib.util.spec_from_file_location("agent_scenarios", SCENARIOS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass가 모듈을 찾을 수 있게 등록한다
    spec.loader.exec_module(module)
    return module


def _csv_rows(path: Path) -> int:
    with path.open("rb") as f:
        return sum(1 for _ in f) - 1  # 헤더 제외


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval_harness.prepare_db",
        description="agent/tests/scenarios.py의 가상 사례로 평가용 DB를 만듭니다.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="DB에 다른 데이터가 있어도 지우고 사례 데이터로 바꾼다 (기존 데이터는 사라진다). "
        "평가 전용 DB에서만 쓴다",
    )
    parser.add_argument(
        "--allow-large",
        action="store_true",
        help=f"--replace로 지울 데이터가 {REPLACE_ROW_LIMIT:,}행을 넘어도 바꾼다",
    )
    args = parser.parse_args(argv)

    import psycopg
    from nl2sql_core.config import Settings
    from nl2sql_core.data.ddl import apply_ddl
    from nl2sql_core.data.load import LoadError, load
    from nl2sql_core.data.preprocess import preprocess
    from nl2sql_core.data.schema import TABLES

    try:
        settings = Settings(_env_file=AGENT / ".env")
        dsn = settings.admin_dsn()
    except Exception as error:  # noqa: BLE001  설정 오류에는 값이 섞일 수 있어 종류만 알린다
        print(
            f"error: DB 설정을 읽지 못했습니다 ({type(error).__name__}). "
            "agent/.env 또는 POSTGRES_* 환경변수를 확인하세요.",
            file=sys.stderr,
        )
        return 2

    scenarios = _load_scenarios()
    with tempfile.TemporaryDirectory(prefix="evaldb-") as tmp:
        raw, processed = Path(tmp) / "raw", Path(tmp) / "processed"
        scenarios.write_scenario_csvs(raw)
        preprocess(raw, processed)
        scenario_counts = {t.name: _csv_rows(processed / t.csv_file) for t in TABLES}

        try:
            # 확인과 테이블 생성은 여기서 끝내고(커밋), 적재는 새 연결로 한다.
            with psycopg.connect(dsn, connect_timeout=5) as conn:
                names = [t.name for t in TABLES]
                found = conn.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema() AND table_name = ANY(%s)",
                    (names,),
                ).fetchall()
                if not found:
                    apply_ddl(conn)
                    print(f"테이블 {len(TABLES)}개를 만들었습니다.")
                elif len(found) != len(TABLES):
                    print("error: 테이블이 일부만 있습니다. DB 상태를 확인하세요.", file=sys.stderr)
                    return 2
                db_counts = {
                    name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                    for name in names
                }
                low, high = conn.execute(
                    "SELECT min(join_sn), max(join_sn) FROM sdb1_i_pt_accd"
                ).fetchone()
                database = conn.execute("SELECT current_database()").fetchone()[0]
                # 행 수가 같을 때만 내용까지 비교한다 (행 수가 다르면 이미 다른 데이터다).
                same = db_counts == scenario_counts and content_matches(conn, TABLES, processed)
            join_range = None if low is None else (int(low), int(high))
            state = data_state(db_counts, scenario_counts, join_range, same_content=same)
            rows = sum(db_counts.values())
            action = decide(state, args.replace, rows=rows, allow_large=args.allow_large)

            if action == "skip":
                print("이미 사례 데이터가 들어 있습니다 (내용까지 같음). 바꾸지 않았습니다.")
                report_b0_readiness()
                return 0
            if action == "refuse":
                print(
                    "error: DB에 든 데이터가 사례 데이터와 달라서 멈췄습니다 "
                    "(행 수, 대상자 번호 범위, 내용 중 하나가 다릅니다). "
                    "지우고 바꾸려면 --replace를 붙여 다시 실행하세요.",
                    file=sys.stderr,
                )
                return 2
            if action == "refuse_large":
                print(
                    f"error: DB '{database}'에 {rows:,}행이 있습니다. 평가용 DB가 아니라 실제 "
                    "데이터일 수 있어서 멈췄습니다. 평가 전용 DB가 맞으면 "
                    "--replace --allow-large로 다시 실행하세요.",
                    file=sys.stderr,
                )
                return 2
            if action == "replace" and state == "other":
                print(f"DB '{database}'의 기존 데이터 {rows:,}행을 지우고 사례 데이터로 바꿉니다.")
            with psycopg.connect(dsn, connect_timeout=5) as conn:
                counts = load(conn, processed, replace=action == "replace")
        except LoadError as error:
            print(f"error: 적재에 실패했습니다 ({error})", file=sys.stderr)
            return 2
        except psycopg.Error as error:
            print(f"error: DB 작업에 실패했습니다 ({type(error).__name__})", file=sys.stderr)
            return 2

    print("사례 데이터를 넣었습니다. 테이블별 행 수")
    for name, rows in counts.items():
        print(f"  {name}: {rows}")
    report_b0_readiness()
    return 0


if __name__ == "__main__":
    sys.exit(main())
