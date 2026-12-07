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

matches_scenario_data는 DB를 바꾸지 않고 사례 데이터가 들어 있는지만 확인한다. B0가 실행 전에
쓴다 (eval_harness.b0.b0_system).
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
import tempfile
from collections.abc import Mapping, Sequence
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
    """연결된 DB에 든 것이 사례 데이터가 아니다. 안내문에는 접속 정보를 넣지 않는다."""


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
    B0를 만들 때 쓴다 (eval_harness.b0.b0_system). 행 수가 다르면 내용은 비교하지 않는다.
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
