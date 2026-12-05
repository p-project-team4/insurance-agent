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

from dotenv import dotenv_values
from insurance_common import Status

from eval_harness.models import Question, load_questions
from eval_harness.scoring import rows_match


@dataclass(frozen=True)
class GoldResult:
    question_id: str
    ok: bool
    expected: list[list[Any]]
    actual: list[list[Any]] | None  # None이면 gold_sql을 실행하지 못했다 (이유는 problem)
    problem: str = ""


AGENT_ENV = Path(__file__).resolve().parents[3] / "agent" / ".env"
TARGET_PLACEHOLDER = "%(target)s"  # gold_sql에서 대상자 번호가 들어갈 자리


def _dotenv(path: Path) -> dict[str, str]:
    """.env 파일을 읽는다. 파일이 없으면 빈 값이다.

    agent의 설정 로더(pydantic-settings)가 쓰는 것과 같은 파서(python-dotenv)로 읽는다.
    줄 끝 주석과 따옴표를 같은 규칙으로 처리해서, prepare_db와 정답 확인이 같은 접속값을 쓴다.
    """
    if not path.is_file():
        return {}
    values = dotenv_values(path, encoding="utf-8")
    return {key: value for key, value in values.items() if value is not None}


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
        params: dict[str, int] | None = None  # 대상자가 없는 질문은 값을 넘기지 않고 실행한다
        problem = ""
        if q.target is None:
            if TARGET_PLACEHOLDER in q.gold_sql:
                problem = f"gold_sql이 {TARGET_PLACEHOLDER}를 쓰는데 target이 없습니다"
        elif q.target.isdigit():
            params = {"target": int(q.target)}
        else:
            problem = "대상자 번호가 숫자가 아닙니다"
        if problem:
            results.append(GoldResult(q.id, False, q.expected_rows, None, problem))
            continue
        rows = conn.execute(q.gold_sql, params).fetchall()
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
