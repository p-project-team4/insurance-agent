"""nl2sql_core 엔진 어댑터 테스트. 가짜 실행기로 DB 없이 돈다. nl2sql_core가 없으면 건너뛴다.

확인하는 것
- 어댑터가 엔진 입구 nl2sql_core.engine.run 을 부르고 공용 EngineResult를 그대로 돌려준다.
- 엔진 상태(EXECUTED/BLOCK/CLARIFY/RETRY/ABSTAIN)가 backend 그래프에서 기대한 응답이 된다.
- DB 오류(EngineError)는 상태가 아니라 예외로 올라와 API가 ERROR(500)로 바꾼다.
- QUERY_SERVICE_ENGINE 으로 mock / nl2sql 을 고른다.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

pytest.importorskip("nl2sql_core.engine", reason="nl2sql_core 미설치 (pip install -e ../agent)")

from fastapi.testclient import TestClient  # noqa: E402
from nl2sql_core.engine import EngineError, QueryOutput  # noqa: E402

from query_service import wiring  # noqa: E402
from query_service.adapters.nl2sql import Nl2SqlEngineAdapter  # noqa: E402
from query_service.api import create_app  # noqa: E402
from query_service.graph.nodes import TRUNCATED_RULE  # noqa: E402
from query_service.mocks import MockQueryEngine, mock_components  # noqa: E402
from query_service.ports import EngineStatus, QueryIR, Scope  # noqa: E402
from query_service.service import TRUNCATED_MESSAGE, QueryService  # noqa: E402

SCOPE = Scope(allowed_join_sns=frozenset({101}))
REQUEST = {"session_id": "s-engine-1", "question": "청구 건수 알려줘", "target": "101"}
PERIOD = {"start": "2019-01", "end": "2019-12", "date_type": "accident_month"}


class FakeExecutor:
    """nl2sql_core.engine.Executor 와 같은 모양의 가짜 실행기 (DB 대신)."""

    def __init__(
        self, rows=((3,),), span=("201806", "202006"), error=None, truncated=False
    ) -> None:
        self.rows = [tuple(r) for r in rows]
        self.truncated = truncated
        self.span = span
        self.error = error
        self.calls: list[tuple[str, list]] = []

    @contextmanager
    def session(self):
        yield self

    def data_range(self, table, column):
        return self.span

    def execute(self, sql, params):
        if self.error:
            raise self.error
        self.calls.append((sql, list(params)))
        return QueryOutput(["claim_count"], self.rows, self.truncated)


def ir(**kwargs) -> QueryIR:
    base = {"subject": "101", "metrics": ["claim_count"], "period": PERIOD}
    return QueryIR.model_validate({**base, **kwargs})


# ---------------------------------------------------------------- 어댑터 단독
def test_executes_through_engine_run() -> None:
    ex = FakeExecutor()
    r = Nl2SqlEngineAdapter(ex).run(ir(), SCOPE)
    assert r.status is EngineStatus.EXECUTED
    assert r.columns == ["claim_count"] and r.rows == [[3]]
    assert r.sql.startswith("SELECT") and 101 in r.params
    assert ex.calls and r.empty_reason is None
    assert r.elapsed_ms is not None


def test_zero_rows_marks_no_match_and_shows_zero() -> None:
    r = Nl2SqlEngineAdapter(FakeExecutor(rows=[])).run(ir(), SCOPE)
    assert r.status is EngineStatus.EXECUTED
    assert r.empty_reason == "NO_MATCH"
    assert r.rows == [[0]]


def test_row_with_zero_value_is_real_zero() -> None:
    r = Nl2SqlEngineAdapter(FakeExecutor(rows=[(0,)])).run(ir(), SCOPE)
    assert r.status is EngineStatus.EXECUTED
    assert r.empty_reason is None
    assert r.rows == [[0]]


def test_out_of_range_abstains_without_executing() -> None:
    ex = FakeExecutor(span=("202101", "202112"))
    r = Nl2SqlEngineAdapter(ex).run(ir(), SCOPE)
    assert (r.status, r.reason_code) == (EngineStatus.ABSTAIN, "ABSTAIN_OUT_OF_RANGE")
    assert ex.calls == []


@pytest.mark.parametrize(
    ("kwargs", "status", "code"),
    [
        ({"subject": "999"}, EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION"),
        ({"subject": "A"}, EngineStatus.BLOCK, "BLOCK_SCOPE_VIOLATION"),
        ({"period": None}, EngineStatus.CLARIFY, "CLARIFY_NO_DATE_TYPE"),
        ({"metrics": ["demo_count"]}, EngineStatus.RETRY, "RETRY_COMPILE_FAILED"),
    ],
)
def test_compile_errors_become_engine_status(kwargs: dict, status, code: str) -> None:
    ex = FakeExecutor()
    r = Nl2SqlEngineAdapter(ex).run(ir(**kwargs), SCOPE)
    assert (r.status, r.reason_code) == (status, code)
    assert r.rows == [] and ex.calls == []


def test_db_error_is_raised_not_a_status() -> None:
    ex = FakeExecutor(error=EngineError("ENGINE_DB_UNAVAILABLE", "DB에 접속하지 못했습니다."))
    with pytest.raises(EngineError):
        Nl2SqlEngineAdapter(ex).run(ir(), SCOPE)


# ---------------------------------------------------------------- 그래프·API 통과
def service_with(ex: FakeExecutor) -> QueryService:
    c = mock_components()
    c.engine = Nl2SqlEngineAdapter(ex)
    return QueryService(c)


def test_mock_interpreter_ir_reaches_engine_and_answers() -> None:
    # 해석은 mock(고정 IR), 엔진은 실제 nl2sql_core.run → Backend → Engine → (가짜)DB 경로
    ex = FakeExecutor(rows=[(7,)])
    client = TestClient(create_app(service_with(ex)))
    res = client.post("/query", json=REQUEST)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ANSWER", body
    assert body["table"] == {"columns": ["보험금 청구 건수"], "rows": [[7]]}
    assert ex.calls and 101 in ex.calls[0][1]


def test_truncated_result_reaches_response() -> None:
    # 엔진이 행 수 상한에서 자른 결과: ANSWER는 유지하되 잘림을 응답·근거에 표시한다
    ex = FakeExecutor(rows=[(1,), (2,)], truncated=True)
    client = TestClient(create_app(service_with(ex)))
    body = client.post("/query", json=REQUEST).json()
    assert body["status"] == "ANSWER", body
    ev = body["evidence"]
    assert ev["truncated"] is True and ev["row_count"] == 2
    assert TRUNCATED_RULE in ev["applied_rules"]
    assert {"check": "행 수 상한 (잘림 여부)", "result": "잘림: 앞부분만 표시"} in ev["validation"]
    assert body["message"] == TRUNCATED_MESSAGE


def test_not_truncated_result_has_flag_false() -> None:
    client = TestClient(create_app(service_with(FakeExecutor())))
    body = client.post("/query", json=REQUEST).json()
    assert body["evidence"]["truncated"] is False
    assert body["message"] is None


def test_db_error_becomes_http_500_error() -> None:
    ex = FakeExecutor(error=EngineError("ENGINE_DB_UNAVAILABLE", "DB에 접속하지 못했습니다."))
    client = TestClient(create_app(service_with(ex)), raise_server_exceptions=False)
    res = client.post("/query", json=REQUEST)
    assert res.status_code == 500
    assert res.json()["status"] == "ERROR"


# ---------------------------------------------------------------- 설정(wiring)
def test_engine_defaults_to_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wiring.ENGINE_ENV, raising=False)
    assert isinstance(wiring.default_components().engine, MockQueryEngine)


def test_engine_nl2sql_uses_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.ENGINE_ENV, "nl2sql")
    monkeypatch.setenv(wiring.ALLOW_MOCK_SCOPE_ENV, "true")  # 모의DB 확인용 허용
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", "test-only")  # 접속은 하지 않는다
    from nl2sql_core.config import get_settings

    get_settings.cache_clear()
    try:
        assert isinstance(wiring.default_components().engine, Nl2SqlEngineAdapter)
    finally:
        get_settings.cache_clear()


def test_unknown_engine_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.ENGINE_ENV, "oracle")
    with pytest.raises(ValueError):
        wiring.default_components()


# ---------------------------------------------------------------- 허용 범위 안전장치 (#43)
def test_nl2sql_with_mock_scope_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """실제 엔진 + 요청 target을 그대로 쓰는 MockTargetScope면 서버를 띄우지 않는다."""
    monkeypatch.setenv(wiring.ENGINE_ENV, "nl2sql")
    monkeypatch.delenv(wiring.ALLOW_MOCK_SCOPE_ENV, raising=False)
    with pytest.raises(RuntimeError, match=wiring.ALLOW_MOCK_SCOPE_ENV):
        wiring.default_components()


@pytest.mark.parametrize("value", ["false", "1", "yes", ""])
def test_allow_mock_scope_needs_exact_true(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(wiring.ENGINE_ENV, "nl2sql")
    monkeypatch.setenv(wiring.ALLOW_MOCK_SCOPE_ENV, value)
    with pytest.raises(RuntimeError):
        wiring.default_components()


def test_mock_engine_with_mock_scope_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wiring.ENGINE_ENV, raising=False)
    monkeypatch.delenv(wiring.ALLOW_MOCK_SCOPE_ENV, raising=False)
    wiring.default_components()  # 오류 없음


def test_nl2sql_with_real_scope_resolver_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """실제 TargetScopeResolver로 바꾸면 허용 설정 없이도 통과한다."""

    class AssignedScope:
        def resolve(self, target):
            return SCOPE

    monkeypatch.delenv(wiring.ALLOW_MOCK_SCOPE_ENV, raising=False)
    wiring.check_scope_safety(AssignedScope())  # 오류 없음


# ---------------------------------------------------------------- 직접 조립 경로 (#51 리뷰)
def _real_db_adapter(monkeypatch: pytest.MonkeyPatch) -> Nl2SqlEngineAdapter:
    """실제 엔진 실행기(PostgresExecutor)를 쓰는 어댑터. 만들 때 접속은 하지 않는다."""
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", "test-only")
    from nl2sql_core.config import get_settings

    get_settings.cache_clear()
    adapter = Nl2SqlEngineAdapter()
    get_settings.cache_clear()
    return adapter


def test_direct_assembly_with_real_engine_and_mock_scope_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QueryService(components)로 직접 조립해도 실제 엔진 + MockTargetScope는 막는다."""
    monkeypatch.delenv(wiring.ALLOW_MOCK_SCOPE_ENV, raising=False)
    c = mock_components()
    c.engine = _real_db_adapter(monkeypatch)
    assert c.engine.uses_real_db is True
    with pytest.raises(RuntimeError, match=wiring.ALLOW_MOCK_SCOPE_ENV):
        QueryService(c)


def test_direct_assembly_allowed_with_explicit_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wiring.ALLOW_MOCK_SCOPE_ENV, "true")
    c = mock_components()
    c.engine = _real_db_adapter(monkeypatch)
    QueryService(c)  # 오류 없음


def test_direct_assembly_with_real_scope_resolver_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class AssignedScope:
        def resolve(self, target):
            return SCOPE

    monkeypatch.delenv(wiring.ALLOW_MOCK_SCOPE_ENV, raising=False)
    c = mock_components()
    c.engine = _real_db_adapter(monkeypatch)
    c.target_scope = AssignedScope()
    QueryService(c)  # 오류 없음


def test_fake_executor_injection_still_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """테스트용 가짜 실행기는 실제 DB가 아니므로 허용 설정 없이 조립된다."""
    monkeypatch.delenv(wiring.ALLOW_MOCK_SCOPE_ENV, raising=False)
    adapter = Nl2SqlEngineAdapter(FakeExecutor(rows=[(1,)]))
    assert adapter.uses_real_db is False
    service_with(FakeExecutor(rows=[(1,)]))  # 오류 없음


# ---------------------------------------------------------------- 접속 대기 시간 (#55)
def test_readonly_executor_passes_backend_connect_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """backend 설정값(QUERY_SERVICE_DB_CONNECT_TIMEOUT)이 엔진 기본 실행기의 connect_timeout으로 간다."""
    import psycopg
    from nl2sql_core.config import get_settings

    from query_service import config
    from query_service.adapters.nl2sql import readonly_executor

    seen: dict = {}

    def fake_connect(*args, **kwargs):
        seen.update(kwargs)
        raise psycopg.OperationalError("fake")

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    monkeypatch.setattr(config, "DB_CONNECT_TIMEOUT_SECONDS", 7)
    monkeypatch.setenv("POSTGRES_READONLY_PASSWORD", "test-only")
    get_settings.cache_clear()
    try:
        ex = readonly_executor()
        with pytest.raises(EngineError):
            with ex.session():
                pass
    finally:
        get_settings.cache_clear()
    assert seen["connect_timeout"] == 7
