"""환경변수로 실제 모듈을 끼우는 조립 함수.

QUERY_SERVICE_INTERPRETER  (질의 해석: 질문 → Query IR)
    mock   (기본) MockInterpreter: 고정 Query IR, LLM 호출 없음
    claude SemanticLayerInterpreter + semantic_layer.claude.claude_interpreter
           모델은 QUERY_SERVICE_CLAUDE_MODEL (없으면 ANTHROPIC_MODEL), 키는 ANTHROPIC_API_KEY.
           pip install -e "../semantic_layer[claude]" 가 필요하다.

QUERY_SERVICE_ENGINE  (조회 엔진: Query IR → SQL → DB)
    mock   (기본) MockQueryEngine: DB 없이 형식만 맞는 가짜 결과
    nl2sql Nl2SqlEngineAdapter → nl2sql_core.engine.run (실제 PostgreSQL, 읽기 전용 계정)
           pip install -e ../agent 가 필요하다.
           DB 접속 정보는 POSTGRES_* 환경변수 또는 실행 폴더의 .env 에서 읽는다.

QUERY_SERVICE_JUDGE  (LLM Judge: SQL 생성 전 IR 의미 검증, #26)
    off    (기본) Judge 노드 없이 interpret → engine (B1)
    claude interpret → judge → engine (B2). JudgeService(claude_judge)
           모델은 QUERY_SERVICE_JUDGE_MODEL (없으면 해석기와 같은 모델 환경변수),
           QUERY_SERVICE_MOCK_DATA_ONLY=true 여야 하고(모의 데이터 전용),
           해석기도 claude 여야 한다 (해석기는 로컬인데 Judge만 질문을 밖으로 보내지 않게).

두 값은 따로 고른다. 예: 해석은 mock(고정 IR) + 엔진은 nl2sql 로 Backend → Engine → DB 연결만 확인.

QUERY_SERVICE_ALLOW_MOCK_SCOPE  (허용 범위 안전장치, #43)
    실제 허용 범위 모듈이 없어서 nl2sql 엔진은 MockTargetScope(요청 target을 그대로 허용)와
    함께 쓰인다. 이 조합은 아무 대상자나 조회할 수 있으므로 기본으로 서버 시작을 막는다.
    모의DB 확인용으로만 true 로 명시해 허용한다.
    default_components()뿐 아니라 QueryService(components)로 직접 조립할 때도
    check_components_safety()로 같은 검사를 한다.
"""

from __future__ import annotations

import os

from query_service.mocks import MockTargetScope, mock_components
from query_service.ports import Components, TargetScopeResolver

INTERPRETER_ENV = "QUERY_SERVICE_INTERPRETER"
JUDGE_ENV = "QUERY_SERVICE_JUDGE"
JUDGE_MODEL_ENVS = ("QUERY_SERVICE_JUDGE_MODEL", "QUERY_SERVICE_CLAUDE_MODEL", "ANTHROPIC_MODEL")
ENGINE_ENV = "QUERY_SERVICE_ENGINE"
ALLOW_MOCK_SCOPE_ENV = "QUERY_SERVICE_ALLOW_MOCK_SCOPE"
MODEL_ENVS = ("QUERY_SERVICE_CLAUDE_MODEL", "ANTHROPIC_MODEL")


def _choice(env: str, allowed: tuple[str, ...]) -> str:
    kind = (os.environ.get(env) or allowed[0]).strip().lower()
    if kind not in allowed:
        raise ValueError(f"{env}는 {' 또는 '.join(allowed)} 여야 합니다: {kind!r}")
    return kind


def _mock_data_only() -> bool:
    return os.getenv("QUERY_SERVICE_MOCK_DATA_ONLY") == "true"


def default_components() -> Components:
    components = mock_components()

    interpreter_kind = _choice(INTERPRETER_ENV, ("mock", "claude"))
    if interpreter_kind == "claude":
        model = next((os.environ[e] for e in MODEL_ENVS if os.environ.get(e)), None)
        if not model:
            raise ValueError(f"{INTERPRETER_ENV}=claude 이면 {MODEL_ENVS[0]}를 지정해야 합니다.")
        from semantic_layer.claude import claude_interpreter

        from query_service.adapters.semantic import SemanticLayerInterpreter

        components.interpreter = SemanticLayerInterpreter(
            claude_interpreter(
                model, mock_data_only=_mock_data_only()
            )
        )

    if _choice(JUDGE_ENV, ("off", "claude")) == "claude":
        # 해석기가 mock(로컬)인데 Judge만 Claude면 질문 원문이 그때만 밖으로 나간다.
        # 질문이 이미 Claude로 가는 claude 해석기와 함께일 때만 켠다 (#52 리뷰).
        if interpreter_kind != "claude":
            raise ValueError(
                f"{JUDGE_ENV}=claude 는 {INTERPRETER_ENV}=claude 와 함께만 쓸 수 있습니다."
            )
        model = next((os.environ[e] for e in JUDGE_MODEL_ENVS if os.environ.get(e)), None)
        if not model:
            raise ValueError(f"{JUDGE_ENV}=claude 이면 {JUDGE_MODEL_ENVS[0]}를 지정해야 합니다.")
        from query_service.judge import JudgeService, claude_judge

        components.judge = JudgeService(claude_judge(model, mock_data_only=_mock_data_only()))

    if _choice(ENGINE_ENV, ("mock", "nl2sql")) == "nl2sql":
        from query_service.adapters.nl2sql import Nl2SqlEngineAdapter

        check_scope_safety(components.target_scope)  # DB 설정을 읽기 전에 먼저 막는다
        components.engine = Nl2SqlEngineAdapter()

    return components


def check_components_safety(components: Components) -> None:
    """조립 방법과 관계없이 실제 DB에 붙는 엔진이면 허용 범위 안전장치를 적용한다 (#43).

    QueryService가 만들어질 때 항상 부른다. 엔진이 uses_real_db=True를 밝힌 경우만 검사하므로
    테스트에서 가짜 실행기나 mock 엔진을 넣는 조립은 그대로 동작한다.
    """
    if getattr(components.engine, "uses_real_db", False):
        check_scope_safety(components.target_scope)


def check_scope_safety(target_scope: TargetScopeResolver) -> None:
    """실제 엔진(nl2sql)에 mock 허용 범위를 붙이려 하면 서버를 띄우지 않는다 (#43).

    MockTargetScope는 요청의 target을 그대로 허용 범위로 만든다. 엔진의 'subject ∈ 허용 범위'
    검사가 요청 값끼리 비교하게 되어, 실제 DB에서 아무 대상자나 조회할 수 있다.
    실제 TargetScopeResolver(담당자 → 배정 대상자)가 생기기 전까지는 모의DB 확인용으로
    QUERY_SERVICE_ALLOW_MOCK_SCOPE=true 를 명시했을 때만 허용한다.
    """
    if isinstance(target_scope, MockTargetScope) and os.getenv(ALLOW_MOCK_SCOPE_ENV) != "true":
        raise RuntimeError(
            f"{ENGINE_ENV}=nl2sql 에서는 요청 target을 그대로 허용하는 MockTargetScope를 쓸 수 "
            f"없습니다. 모의DB 확인용이면 {ALLOW_MOCK_SCOPE_ENV}=true 로 명시하세요."
        )
