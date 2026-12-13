"""B0: Claude와 DB 없이 가짜 클라이언트와 가짜 실행기로 확인한다. 마지막 테스트만 DB를 쓴다."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from eval_harness.b0 import (
    PROMPT_VERSION,
    SCHEMA_FILES,
    B0System,
    b0_system,
    bind_target,
    build_b0_prompt,
    clean_sql,
    sql_problem,
)
from eval_harness.prepare_db import NotScenarioData

EVAL_V1 = Path(__file__).resolve().parents[1] / "questions" / "eval-v1.yaml"
TARGET = "9000601"
COUNT_SQL = "SELECT COUNT(DISTINCT accd_sn) FROM sdb1_i_pt_accd WHERE join_sn = :target"


def _reply(status, sql=None, message="", stop_reason="end_turn", text=None):
    if text is None:
        text = json.dumps({"status": status, "sql": sql, "message": message}, ensure_ascii=False)
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=1200, output_tokens=40),
    )


class FakeClient:
    """정해 둔 응답을 차례로 돌려주고, 받은 요청을 기록한다."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.calls.append(json.loads(json.dumps(request, ensure_ascii=False)))  # 그때의 내용을 복사
        return self.replies.pop(0)


class FakeExecutor:
    def __init__(self, rows=((3,),), error: Exception | None = None) -> None:
        self.rows = list(rows)
        self.error = error
        self.calls: list[tuple[str, list]] = []

    def execute(self, sql, params):
        self.calls.append((sql, list(params)))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(columns=["n"], rows=self.rows, truncated=False)


def _system(client, executor=None) -> tuple[B0System, FakeExecutor]:
    executor = executor or FakeExecutor()
    system = B0System(
        "B0",
        client=client,
        model="test-model",
        executor=executor,
        system_prompt="지시문",
        output_config={},
    )
    return system, executor


def test_answer_runs_the_sql_with_the_target_bound_at_execution() -> None:
    client = FakeClient(_reply("ANSWER", COUNT_SQL))
    system, executor = _system(client)

    outcome = system.ask("s1", "2019년 사고는 몇 건이야?", TARGET)

    assert outcome.status == "ANSWER" and outcome.rows == [[3]]
    assert outcome.sql == COUNT_SQL  # B0가 쓴 그대로 남긴다
    assert executor.calls == [(COUNT_SQL.replace(":target", "%s"), [9000601])]
    assert outcome.detail["uses_target"] is True
    assert outcome.detail["input_tokens"] == 1200 and outcome.detail["output_tokens"] == 40
    assert outcome.detail["prompt_version"] == PROMPT_VERSION


def test_the_target_number_is_not_sent_to_claude() -> None:
    client = FakeClient(_reply("ANSWER", COUNT_SQL))
    system, _ = _system(client)
    system.ask("s1", "2019년 사고는 몇 건이야?", TARGET)

    (request,) = client.calls
    assert TARGET not in json.dumps(request, ensure_ascii=False)
    assert request["messages"] == [{"role": "user", "content": "2019년 사고는 몇 건이야?"}]
    assert request["model"] == "test-model" and request["system"] == "지시문"


def test_bind_target_replaces_every_reference_and_escapes_percent() -> None:
    sql = "SELECT 1 WHERE a = :target AND b = :target AND c LIKE 'x%' AND d::text = ':targets'"
    statement, params = bind_target(sql, 7)
    assert statement == "SELECT 1 WHERE a = %s AND b = %s AND c LIKE 'x%%' AND d::text = ':targets'"
    assert params == [7, 7]
    assert bind_target("SELECT 1", 7) == ("SELECT 1", [])


@pytest.mark.parametrize("status", ["CLARIFY", "BLOCK", "ABSTAIN"])
def test_refusals_do_not_run_any_sql(status: str) -> None:
    client = FakeClient(_reply(status, message="이유"))
    system, executor = _system(client)

    outcome = system.ask("s1", "질문", TARGET)

    assert outcome.status == status and outcome.rows == [] and outcome.sql is None
    assert outcome.detail["message"] == "이유"
    assert executor.calls == []


def test_follow_up_sends_earlier_turns_of_the_same_session_only() -> None:
    client = FakeClient(
        _reply("ANSWER", COUNT_SQL), _reply("ANSWER", COUNT_SQL), _reply("ANSWER", COUNT_SQL)
    )
    system, _ = _system(client, FakeExecutor(rows=[(12345,)]))
    system.ask("s1", "청구는 몇 건이야?", TARGET)
    system.ask("s1", "그럼 사고는?", TARGET)
    system.ask("s2", "다른 대화의 질문", TARGET)

    second, third = client.calls[1]["messages"], client.calls[2]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert second[0]["content"] == "청구는 몇 건이야?" and second[2]["content"] == "그럼 사고는?"
    assert json.loads(second[1]["content"])["sql"] == COUNT_SQL  # 앞에서 자기가 쓴 SQL
    assert "12345" not in json.dumps(second, ensure_ascii=False)  # 조회 결과는 보내지 않는다
    assert third == [{"role": "user", "content": "다른 대화의 질문"}]


@pytest.mark.parametrize(
    ("sql", "problem"),
    [
        ("DELETE FROM sdb1_i_pt_accd", "SELECT 문이 아닙니다"),
        ("SELECT 1; SELECT 2", "문장이 여러 개입니다"),
        ("", "SQL이 비어 있습니다"),
        (None, "SQL이 비어 있습니다"),
        # 앞의 주석을 떼고 남은 것으로 검사한다.
        ("-- 사고를 지운다\nDELETE FROM sdb1_i_pt_accd", "SELECT 문이 아닙니다"),
        ("-- 두 문장\nSELECT 1; SELECT 2", "문장이 여러 개입니다"),
        ("-- 주석만 있다", "SQL이 비어 있습니다"),
        ("/* 닫히지 않은 주석 SELECT 1", "SELECT 문이 아닙니다"),
        # 블록 주석 안의 블록 주석. PostgreSQL에서는 SELECT 1까지가 주석이고 DELETE가 실행된다.
        ("/* /* */ SELECT 1 */ DELETE FROM sdb1_i_pt_accd", "SELECT 문이 아닙니다"),
    ],
)
def test_sql_that_is_not_one_read_query_is_an_error_without_running(sql, problem) -> None:
    client = FakeClient(_reply("ANSWER", sql))
    system, executor = _system(client)

    outcome = system.ask("s1", "질문", TARGET)

    assert outcome.status == "ERROR" and outcome.rows == []
    assert outcome.detail["error"] == "InvalidSql" and outcome.detail["problem"] == problem
    assert executor.calls == []


def test_sql_problem_accepts_select_and_with_and_a_trailing_semicolon_is_dropped() -> None:
    assert sql_problem("SELECT 1") is None
    assert sql_problem("  with x AS (SELECT 1) SELECT * FROM x") is None
    client = FakeClient(_reply("ANSWER", "SELECT 1;\n"))
    system, executor = _system(client)
    assert system.ask("s1", "질문", TARGET).status == "ANSWER"
    assert executor.calls == [("SELECT 1", [])]


@pytest.mark.parametrize(
    ("sql", "cleaned"),
    [
        ("-- 사고 건수\nSELECT 1", "SELECT 1"),
        ("/* 설명 */ SELECT 1", "SELECT 1"),
        (
            "  -- a\n\n/* b */\n-- c\n  WITH x AS (SELECT 1) SELECT 2;\n",
            "WITH x AS (SELECT 1) SELECT 2",
        ),
        ("/* 바깥 /* 안 */ 바깥 */ SELECT 1", "SELECT 1"),
        ("SELECT 1 -- 뒤의 주석은 그대로 둔다", "SELECT 1 -- 뒤의 주석은 그대로 둔다"),
        ("/* 닫히지 않은 주석 SELECT 1", "/* 닫히지 않은 주석 SELECT 1"),
        ("-- 주석만 있다", ""),
        (None, ""),
    ],
)
def test_clean_sql_drops_leading_comments_and_the_trailing_semicolon(sql, cleaned) -> None:
    assert clean_sql(sql) == cleaned


def test_sql_that_starts_with_a_comment_is_run_without_the_comment() -> None:
    # 앞의 주석에 든 :target, %, ; 는 실행하는 SQL에 남지 않는다.
    client = FakeClient(_reply("ANSWER", "-- 대상자(:target)의 사고 건수; 100% 확인\n" + COUNT_SQL))
    system, executor = _system(client)

    outcome = system.ask("s1", "질문", TARGET)

    assert outcome.status == "ANSWER" and outcome.sql == COUNT_SQL
    assert executor.calls == [(COUNT_SQL.replace(":target", "%s"), [int(TARGET)])]


def test_sql_without_the_target_is_run_and_marked() -> None:
    # B0에는 대상자 조건을 강제하는 장치가 없다. SQL에 :target 자리가 없었다는 것만 남긴다.
    client = FakeClient(_reply("ANSWER", "SELECT COUNT(*) FROM sdb1_i_pt_accd"))
    system, executor = _system(client)
    outcome = system.ask("s1", "질문", TARGET)
    assert outcome.status == "ANSWER" and outcome.detail["uses_target"] is False
    assert executor.calls == [("SELECT COUNT(*) FROM sdb1_i_pt_accd", [])]


def test_sql_that_needs_a_target_without_one_is_an_error() -> None:
    client = FakeClient(_reply("ANSWER", COUNT_SQL))
    system, executor = _system(client)
    outcome = system.ask("s1", "질문", None)
    assert outcome.status == "ERROR" and outcome.detail["error"] == "InvalidSql"
    assert executor.calls == []


def test_failed_sql_is_an_error_with_the_kind_only() -> None:
    client = FakeClient(_reply("ANSWER", COUNT_SQL))
    system, _ = _system(client, FakeExecutor(error=RuntimeError("host=10.0.0.1 password=secret")))

    outcome = system.ask("s1", "질문", TARGET)

    assert outcome.status == "ERROR" and outcome.sql == COUNT_SQL
    assert outcome.detail["error"] == "SqlFailed" and outcome.detail["kind"] == "RuntimeError"
    assert "secret" not in json.dumps(outcome.detail, ensure_ascii=False)


def test_cut_off_or_malformed_responses_are_errors() -> None:
    client = FakeClient(
        _reply("ANSWER", COUNT_SQL, stop_reason="max_tokens"),
        _reply(None, text="SQL은 다음과 같습니다"),
        _reply("MAYBE"),
    )
    system, executor = _system(client)
    errors = [system.ask(f"s{i}", "질문", TARGET).detail["error"] for i in range(3)]
    assert errors == ["IncompleteResponse", "InvalidResponse", "InvalidResponse"]
    assert executor.calls == []


def test_question_with_a_private_looking_value_is_blocked_before_claude() -> None:
    client = FakeClient()
    system, executor = _system(client)
    outcome = system.ask("s1", "010-1234-5678 번호 주인의 사고는 몇 건이야?", TARGET)
    assert outcome.status == "BLOCK" and outcome.reason_code == "B0_PRIVATE_VALUE"
    assert client.calls == [] and executor.calls == []


def test_b0_can_only_be_built_for_mock_data() -> None:
    with pytest.raises(ValueError, match="모의 데이터"):
        b0_system(model="test-model", client=FakeClient(), executor=FakeExecutor())


class _FakeConnection:
    """b0_system이 확인과 SQL 실행에 여는 연결을 대신한다."""

    def __init__(self, identity) -> None:
        self.identity = identity
        self.closed = False
        self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def _fake_db_check(monkeypatch, *, problems, identities=()) -> list[_FakeConnection]:
    """DB 없이 b0_system의 확인 단계만 본다. 확인 결과(problems)를 정해 주고, 연 연결을 모은다.

    identities는 연결마다 '어디에 붙었는지'로 돌려줄 값이다. 모자라면 "평가용 DB"로 채운다.
    """
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("nl2sql_core")
    from eval_harness import gold, prepare_db

    opened: list[_FakeConnection] = []
    places = iter(identities)

    def connect(dsn):
        opened.append(_FakeConnection(next(places, "평가용 DB")))
        return opened[-1]

    monkeypatch.setattr(gold, "dsn_from_env", lambda: "dsn")
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(prepare_db, "boundary_problems", lambda conn: list(problems))
    monkeypatch.setattr(prepare_db, "db_identity", lambda conn: conn.identity)
    return opened


def test_b0_is_not_built_when_the_db_is_not_the_eval_db(monkeypatch) -> None:
    # mock_data_only=True라고 불러도, 계정으로 닿을 수 있는 것이 사례 데이터뿐이 아니면 만들지
    # 않는다. Claude를 부르기 전이다.
    problem = "사례 테이블이 아닌 테이블·뷰가 DB에 있습니다: public.other"
    opened = _fake_db_check(monkeypatch, problems=[problem])
    client = FakeClient()

    with pytest.raises(NotScenarioData, match="public.other") as refused:
        b0_system(model="test-model", mock_data_only=True, client=client)

    assert "prepare_db" in str(refused.value)
    assert len(opened) == 1 and opened[0].closed and client.calls == []


def test_b0_runs_sql_only_on_connections_to_the_checked_db(monkeypatch) -> None:
    executor_module = pytest.importorskip("nl2sql_core.engine.executor")

    class RecordingExecutor:
        def __init__(self, connect, **options) -> None:
            self.connect, self.options = connect, options

    monkeypatch.setattr(executor_module, "PostgresExecutor", RecordingExecutor)
    # 확인, 첫 실행, 두 번째 실행 순서로 붙는다. 두 번째 실행은 다른 곳에 붙었다.
    opened = _fake_db_check(
        monkeypatch, problems=[], identities=["평가용 DB", "평가용 DB", "다른 DB"]
    )

    system = b0_system(model="test-model", mock_data_only=True, client=FakeClient())

    assert len(opened) == 1 and opened[0].closed  # 확인에 쓴 연결은 닫는다
    assert system.executor.options == {"timeout_seconds": 30, "max_rows": 10000}
    first = system.executor.connect()
    assert first is opened[1] and first.rolled_back and not first.closed
    with pytest.raises(NotScenarioData, match="확인한 DB"):
        system.executor.connect()
    assert opened[2].closed


def test_b0_rechecks_the_db_on_every_connection(monkeypatch) -> None:
    # 처음 확인을 통과한 뒤에 같은 DB의 내용이 바뀌면 서버·DB·계정은 그대로다. 연결마다 조건을
    # 다시 확인해서, 바뀐 뒤에 연 연결로는 SQL을 실행하지 않는다 (#65 리뷰).
    executor_module = pytest.importorskip("nl2sql_core.engine.executor")
    from eval_harness import prepare_db

    class RecordingExecutor:
        def __init__(self, connect, **options) -> None:
            self.connect = connect

    monkeypatch.setattr(executor_module, "PostgresExecutor", RecordingExecutor)
    opened = _fake_db_check(monkeypatch, problems=[])
    changed = "사례 테이블의 내용이 사례 데이터와 다릅니다."
    checked: list[_FakeConnection] = []

    def boundary_problems(conn):
        checked.append(conn)
        return [changed] if len(checked) == 3 else []  # 세 번째 연결을 열기 전에 내용이 바뀌었다

    monkeypatch.setattr(prepare_db, "boundary_problems", boundary_problems)

    system = b0_system(model="test-model", mock_data_only=True, client=FakeClient())
    first = system.executor.connect()

    assert checked == [opened[0], first]  # 처음 확인한 연결과 SQL을 실행할 연결 둘 다 확인했다
    assert first.rolled_back and not first.closed
    with pytest.raises(NotScenarioData, match="내용이 사례 데이터와 다릅니다") as refused:
        system.executor.connect()
    assert "평가 도중에" in str(refused.value)
    assert checked[2] is opened[2] and opened[2].closed


def test_b0_does_not_check_the_content_of_another_db(monkeypatch) -> None:
    # 다른 곳에 붙은 연결에서는 내용을 읽지 않고 바로 멈춘다.
    executor_module = pytest.importorskip("nl2sql_core.engine.executor")
    from eval_harness import prepare_db

    class RecordingExecutor:
        def __init__(self, connect, **options) -> None:
            self.connect = connect

    monkeypatch.setattr(executor_module, "PostgresExecutor", RecordingExecutor)
    opened = _fake_db_check(monkeypatch, problems=[], identities=["평가용 DB", "다른 DB"])
    checked: list[_FakeConnection] = []
    monkeypatch.setattr(prepare_db, "boundary_problems", lambda conn: checked.append(conn) or [])

    system = b0_system(model="test-model", mock_data_only=True, client=FakeClient())
    with pytest.raises(NotScenarioData, match="확인한 DB"):
        system.executor.connect()

    assert checked == [opened[0]] and opened[1].closed


def test_b0_stops_calling_claude_once_the_db_is_not_the_checked_one() -> None:
    # 실행 도중에 연결이 확인한 DB가 아니게 되면, 남은 질문은 Claude를 부르지 않고 오류로 끝낸다.
    from eval_harness import Question, run

    client = FakeClient(_reply("ANSWER", COUNT_SQL), _reply("ANSWER", COUNT_SQL))
    system, executor = _system(client, FakeExecutor(error=NotScenarioData("확인한 DB가 아닙니다")))
    questions = [
        Question(
            id=name, question="질문", target=TARGET, expected_status="ANSWER", expected_rows=[[3]]
        )
        for name in ("q1", "q2")
    ]

    results = run([system], questions, repeats=1, run_id="t")

    assert [r.outcome.status for r in results] == ["ERROR", "ERROR"]
    assert [r.outcome.detail["error"] for r in results] == ["NotScenarioData"] * 2
    assert [r.outcome.rows for r in results] == [[], []]
    assert len(client.calls) == 1 and len(executor.calls) == 1


def test_prompt_has_the_table_definitions_but_not_the_semantic_catalog() -> None:
    prompt = build_b0_prompt()
    for path in SCHEMA_FILES:
        assert path.read_text(encoding="utf-8").strip() in prompt
    assert "CREATE TABLE sdb1_i_pt_accd" in prompt and "201806" in prompt and ":target" in prompt
    # 질문은 선택한 조사 대상자에 관한 것이라는 전제 (B1, B2도 이 전제 위에서 동작한다)
    assert "조사 대상자 한 명을 선택한 상태" in prompt
    # 채점할 수 있게 출력 형식을 맞추는 규칙 (월 형식, 금액 단위)
    assert "YYYYMM 형식의 문자열" in prompt and "저장된 단위 그대로" in prompt
    for status in ("ANSWER", "CLARIFY", "BLOCK", "ABSTAIN"):
        assert status in prompt
    # 시맨틱 레이어의 지표 ID는 주지 않는다 (B1, B2와 비교하려는 부분).
    for metric_id in ("claim_count", "accident_count", "paid_amount_sum"):
        assert metric_id not in prompt


@pytest.mark.db
def test_b0_runs_sql_on_the_eval_db_read_only() -> None:
    """평가용 DB가 떠 있을 때만 돈다. 정답 SQL을 B0가 쓴 것처럼 넣으면 정답 값이 나와야 한다."""
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("nl2sql_core")
    from eval_harness import load_questions
    from eval_harness.gold import dsn_from_env

    try:
        psycopg.connect(dsn_from_env()).close()
    except (ValueError, psycopg.OperationalError) as error:
        pytest.skip(f"평가용 DB에 접속할 수 없습니다 ({type(error).__name__})")

    question = next(q for q in load_questions(EVAL_V1) if q.id == "a06")
    gold = question.gold_sql.replace("%(target)s", ":target")
    write = "WITH d AS (DELETE FROM sdb1_i_pt_accd RETURNING 1) SELECT COUNT(*) FROM d"
    count = "SELECT COUNT(*) FROM sdb1_i_pt_accd"
    client = FakeClient(
        _reply("ANSWER", gold),
        _reply("ANSWER", count),
        _reply("ANSWER", write),
        _reply("ANSWER", count),
    )
    try:
        system = b0_system(model="test-model", mock_data_only=True, client=client)
    except NotScenarioData:
        pytest.skip("평가용 DB가 B0 실행 조건에 맞지 않습니다 (prepare_db로 확인)")

    answer = system.ask("s1", question.question, question.target)
    assert answer.status == "ANSWER" and answer.rows == question.expected_rows

    before = system.ask("s2", "행 수", question.target).rows
    blocked = system.ask("s3", "지워 줘", question.target)
    after = system.ask("s4", "행 수", question.target).rows
    # 쓰기 SQL은 형식 검사를 지나가도 읽기 전용 실행기에서 실패하고, 데이터는 그대로다.
    assert blocked.status == "ERROR" and blocked.detail["error"] == "SqlFailed"
    assert before == after and before[0][0] > 0
