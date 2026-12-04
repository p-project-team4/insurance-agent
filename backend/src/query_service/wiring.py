"""환경변수로 실제 모듈을 끼우는 조립 함수.

QUERY_SERVICE_INTERPRETER
    mock   (기본) MockInterpreter: 고정 Query IR, LLM 호출 없음
    claude SemanticLayerInterpreter + semantic_layer.claude.claude_interpreter
           모델은 QUERY_SERVICE_CLAUDE_MODEL (없으면 ANTHROPIC_MODEL), 키는 ANTHROPIC_API_KEY.
           pip install -e "../semantic_layer[claude]" 가 필요하다.

기본 엔진은 mock이다. 실제 Engine run() 연결은 Backend 통합 작업이다.
"""

from __future__ import annotations

import os

from query_service.mocks import mock_components
from query_service.ports import Components

INTERPRETER_ENV = "QUERY_SERVICE_INTERPRETER"
MODEL_ENVS = ("QUERY_SERVICE_CLAUDE_MODEL", "ANTHROPIC_MODEL")


def default_components() -> Components:
    components = mock_components()
    kind = (os.environ.get(INTERPRETER_ENV) or "mock").strip().lower()
    if kind == "mock":
        return components
    if kind == "claude":
        model = next((os.environ[e] for e in MODEL_ENVS if os.environ.get(e)), None)
        if not model:
            raise ValueError(f"{INTERPRETER_ENV}=claude 이면 {MODEL_ENVS[0]}를 지정해야 합니다.")
        from semantic_layer.claude import claude_interpreter

        from query_service.adapters.semantic import SemanticLayerInterpreter

        components.interpreter = SemanticLayerInterpreter(
            claude_interpreter(
                model, mock_data_only=os.getenv("QUERY_SERVICE_MOCK_DATA_ONLY") == "true"
            )
        )
        return components
    raise ValueError(f"{INTERPRETER_ENV}는 mock 또는 claude 여야 합니다: {kind!r}")
