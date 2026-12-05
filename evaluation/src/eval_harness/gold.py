"""정답 확인: 질문 파일의 gold_sql을 평가용 DB에서 실행해 expected_rows와 같은지 본다.

실행 (evaluation/ 에서, 평가용 DB가 켜져 있어야 한다):

    python -m eval_harness.gold questions/eval-v1.yaml

접속 정보는 환경변수 POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_READONLY_USER,
POSTGRES_READONLY_PASSWORD에서 읽고, 없는 값은 agent/.env에서 읽는다 (읽기 전용 계정).
기대 상태가 ANSWER인데 gold_sql이 없는 질문도 실패로 본다.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from insurance_common import Status

from eval_harness.models import Question, load_questions
from eval_harness.scoring import rows_match


@dataclass(frozen=True)
class GoldResult:
    question_id: str
    ok: bool
    expected: list[list[Any]]
    actual: list[list[Any]] | None  # None이면 gold_sql이 없거나 대상자 번호가 숫자가 아니다
    problem: str = ""


AGENT_ENV = Path(__file__).resolve().parents[3] / "agent" / ".env"


def _dotenv(path: Path) -> dict[str, str]:
    """KEY=VALUE 줄만 읽는다. 파일이 없으면 빈 값이다."""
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


def dsn_from_env(env: Mapping[str, str] | None = None) -> str:
    """읽기 전용 계정 접속 문자열. 비밀번호가 들어 있으니 출력하지 않는다.

    env를 주지 않으면 환경변수를 쓰고, 없는 값은 agent/.env에서 읽는다.
    """
    if env is None:
        env = {**_dotenv(AGENT_ENV), **os.environ}
    password = env.get("POSTGRES_READONLY_PASSWORD")
    if not password:
        raise ValueError("POSTGRES_READONLY_PASSWORD 환경변수가 필요합니다 (agent/.env 참고).")

    from psycopg.conninfo import make_conninfo  # 선택 의존성(db). 접속할 때만 필요하다

    return make_conninfo(
        host=env.get("POSTGRES_HOST", "localhost"),
        port=env.get("POSTGRES_PORT", "5432"),
        dbname=env.get("POSTGRES_DB", "nl2sql"),
        user=env.get("POSTGRES_READONLY_USER", "nl2sql_reader"),
        password=password,
        connect_timeout=5,
    )


def check_gold(questions: Sequence[Question], conn: Any) -> list[GoldResult]:
    """답해야 하는 질문마다 gold_sql을 실행해 expected_rows와 비교한다."""
    results: list[GoldResult] = []
    for q in questions:
        if q.expected_status is not Status.ANSWER:
            continue
        assert q.expected_rows is not None
        if q.gold_sql is None:
            results.append(GoldResult(q.id, False, q.expected_rows, None, "gold_sql이 없습니다"))
            continue
        if q.target is None or not q.target.isdigit():
            problem = "대상자 번호가 숫자가 아닙니다"
            results.append(GoldResult(q.id, False, q.expected_rows, None, problem))
            continue
        rows = conn.execute(q.gold_sql, {"target": int(q.target)}).fetchall()
        actual = [list(row) for row in rows]
        ok = rows_match(q.expected_rows, actual)
        problem = "" if ok else "정답 SQL의 결과가 expected_rows와 다릅니다"
        results.append(GoldResult(q.id, ok, q.expected_rows, actual, problem))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval_harness.gold",
        description="질문 파일의 정답 SQL을 평가용 DB에서 실행해 정답 값과 비교합니다.",
    )
    parser.add_argument("questions", help="질문 파일 (YAML)")
    args = parser.parse_args(argv)

    import psycopg

    questions = load_questions(args.questions)
    try:
        with psycopg.connect(dsn_from_env()) as conn:
            results = check_gold(questions, conn)
    except (ValueError, psycopg.OperationalError) as error:
        # 접속 오류 메시지에는 주소가 섞일 수 있어서 종류만 알린다.
        detail = str(error) if isinstance(error, ValueError) else type(error).__name__
        print(f"error: 평가용 DB에 접속하지 못했습니다 ({detail})", file=sys.stderr)
        return 2

    for r in results:
        mark = "일치" if r.ok else f"불일치: {r.problem}"
        print(f"{r.question_id}: {mark}")
        if not r.ok:
            print(f"  expected_rows: {r.expected}")
            print(f"  정답 SQL 결과: {r.actual}")
    failed = sum(not r.ok for r in results)
    print(f"정답 확인 {len(results) - failed}/{len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
