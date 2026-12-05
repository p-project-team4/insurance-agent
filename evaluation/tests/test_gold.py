from pathlib import Path

import pytest

from eval_harness import Question
from eval_harness.gold import _dotenv, check_gold, dsn_from_env

EVAL_V1 = Path(__file__).resolve().parents[1] / "questions" / "eval-v1.yaml"


class FakeConn:
    """정해진 행을 돌려주고, 받은 SQL과 파라미터를 기록한다."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return self.rows


def _answer(qid: str, expected, gold_sql="SELECT %(target)s", target="9000101") -> Question:
    return Question(
        id=qid,
        question="몇 건이야?",
        target=target,
        expected_status="ANSWER",
        expected_rows=expected,
        gold_sql=gold_sql,
    )


def test_matching_result_passes_and_target_is_sent_as_a_number() -> None:
    conn = FakeConn([(3,)])
    (result,) = check_gold([_answer("a", [[3]])], conn)
    assert result.ok and result.actual == [[3]]
    assert conn.calls == [("SELECT %(target)s", {"target": 9000101})]


def test_different_result_fails_with_both_values() -> None:
    (result,) = check_gold([_answer("a", [[3]])], FakeConn([(9,)]))
    assert not result.ok
    assert (result.expected, result.actual) == ([[3]], [[9]])


def test_answer_question_without_gold_sql_fails() -> None:
    (result,) = check_gold([_answer("a", [[3]], gold_sql=None)], FakeConn([]))
    assert not result.ok and "gold_sql" in result.problem


def test_gold_sql_without_a_target_runs_without_parameters() -> None:
    # 대상자 번호가 필요 없는 정답 SQL(전체 집계 등)도 실행해서 확인한다.
    conn = FakeConn([(3,)])
    (result,) = check_gold([_answer("a", [[3]], gold_sql="SELECT 3", target=None)], conn)
    assert result.ok and result.actual == [[3]]
    assert conn.calls == [("SELECT 3", None)]


def test_gold_sql_that_needs_a_target_fails_when_the_target_is_missing() -> None:
    conn = FakeConn([(3,)])
    (result,) = check_gold([_answer("a", [[3]], target=None)], conn)
    assert not result.ok and "target이 없습니다" in result.problem
    assert conn.calls == []  # 실행하지 않는다


def test_non_numeric_target_fails_without_running() -> None:
    conn = FakeConn([(3,)])
    (result,) = check_gold([_answer("a", [[3]], target="abc")], conn)
    assert not result.ok and "숫자" in result.problem
    assert conn.calls == []


def test_refusal_questions_are_skipped() -> None:
    refusal = Question(id="c", question="건수 알려줘", expected_status="CLARIFY")
    assert check_gold([refusal], FakeConn([])) == []


def test_gold_sql_is_only_for_answer_questions() -> None:
    with pytest.raises(ValueError, match="gold_sql"):
        Question(id="c", question="건수 알려줘", expected_status="CLARIFY", gold_sql="SELECT 1")


def test_dotenv_handles_comments_and_quotes(tmp_path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "# 평가용 DB\n"
        "POSTGRES_PORT=5432 # local evaluation DB\n"
        'POSTGRES_READONLY_PASSWORD="pw\'"\n'
        "POSTGRES_DB='nl2sql'\n",
        encoding="utf-8",
    )
    values = _dotenv(path)
    assert values["POSTGRES_PORT"] == "5432"  # 줄 끝 주석은 값이 아니다
    assert values["POSTGRES_READONLY_PASSWORD"] == "pw'"  # 값 안의 따옴표는 남는다
    assert values["POSTGRES_DB"] == "nl2sql"
    assert _dotenv(tmp_path / "없는파일") == {}


def test_dotenv_reads_the_same_values_as_the_agent_settings(tmp_path, monkeypatch) -> None:
    """prepare_db(agent의 Settings)와 정답 확인(_dotenv)이 같은 접속값을 읽는다."""
    pytest.importorskip("psycopg")
    config = pytest.importorskip("nl2sql_core.config")
    for key in ("POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_READONLY_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "POSTGRES_PORT=55432 # 줄 끝 주석\n"
        'POSTGRES_DB="evaldb"\n'
        "POSTGRES_READONLY_PASSWORD='p w\"'\n",
        encoding="utf-8",
    )
    settings = config.Settings(_env_file=path)
    values = _dotenv(path)
    assert int(values["POSTGRES_PORT"]) == settings.postgres_port == 55432
    assert values["POSTGRES_DB"] == settings.postgres_db == "evaldb"
    password = settings.postgres_readonly_password.get_secret_value()
    assert values["POSTGRES_READONLY_PASSWORD"] == password == 'p w"'


def test_dsn_needs_the_readonly_password() -> None:
    # psycopg(선택 의존성)가 없어도 이 검사는 돈다.
    with pytest.raises(ValueError, match="POSTGRES_READONLY_PASSWORD"):
        dsn_from_env({})


def test_dsn_uses_the_readonly_account() -> None:
    pytest.importorskip("psycopg")
    dsn = dsn_from_env({"POSTGRES_READONLY_PASSWORD": "pw", "POSTGRES_PORT": "55432"})
    assert "port=55432" in dsn and "user=nl2sql_reader" in dsn


@pytest.mark.db
def test_eval_v1_gold_sql_matches_expected_rows_on_the_eval_db() -> None:
    """평가용 DB가 떠 있을 때만 돈다 (python -m eval_harness.prepare_db 로 준비)."""
    psycopg = pytest.importorskip("psycopg")
    from eval_harness import load_questions

    try:
        conn = psycopg.connect(dsn_from_env())
    except (ValueError, psycopg.OperationalError) as error:
        pytest.skip(f"평가용 DB에 접속할 수 없습니다 ({type(error).__name__})")
    with conn:
        results = check_gold(load_questions(EVAL_V1), conn)
    assert len(results) == 15
    assert [r.question_id for r in results if not r.ok] == []
