"""실제 시스템을 System 모양으로 감싼다.

B1, B2는 백엔드 그래프(query_service.QueryService)를 프로세스 안에서 직접 부른다.
둘의 차이는 Judge를 켜는지뿐이다 (QUERY_SERVICE_JUDGE=off|claude).
B0(LLM이 SQL을 직접 작성)는 다음 PR에서 추가한다.

backend 패키지가 필요하다 (pip install -e ../backend). 실제 엔진을 쓰려면 agent 패키지와
평가용 DB도 필요하다 (README의 '평가용 DB 준비').
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from eval_harness.models import Outcome


@contextmanager
def _environment(values: Mapping[str, str]) -> Iterator[None]:
    """환경변수를 잠깐 바꿨다가 원래대로 돌린다. 백엔드 조립 함수가 환경변수를 읽기 때문이다."""
    before = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, old in before.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class BackendSystem:
    """QueryService 하나를 System 모양으로 감싼다. 질문 하나가 QueryService.ask() 한 번이다."""

    def __init__(self, name: str, service: Any) -> None:
        self.name = name
        self.service = service

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        from query_service.contracts import QueryRequest

        request = QueryRequest(session_id=session_id, question=question, target=target)
        response = self.service.ask(request)
        return Outcome(
            status=response.status.value,
            rows=response.table.rows if response.table else [],
            reason_code=response.reason_code,
            sql=response.evidence.sql,
            detail=self._detail(session_id),
        )

    def _detail(self, session_id: str) -> dict[str, Any]:
        """응답에는 없고 그래프 상태에만 있는 기록: 지나간 노드, 재해석, Judge 판정."""
        snapshot = self.service.graph.get_state({"configurable": {"thread_id": session_id}})
        state = snapshot.values or {}
        return {
            "node_trace": list(state.get("node_trace", [])),
            "retry_count": state.get("retry_count", 0),
            "retry_reasons": list(state.get("retry_reasons", [])),
            "judge": [
                {"action": j.get("action"), "error_types": list(j.get("error_types", []))}
                for j in state.get("judge", [])
            ],
        }


def backend_system(name: str, *, judge: bool, model: str) -> BackendSystem:
    """Claude 해석기와 실제 엔진으로 백엔드를 조립한다. judge=False면 B1, True면 B2다.

    ANTHROPIC_API_KEY와 DB 접속 정보(POSTGRES_*)는 환경변수에 있어야 한다.
    허용 대상자는 요청의 target 하나다 (백엔드의 MockTargetScope). 평가에서는 질문 파일의
    target이 '선택한 조사 대상'이므로 그대로 쓴다.
    """
    settings = {
        "QUERY_SERVICE_INTERPRETER": "claude",
        "QUERY_SERVICE_CLAUDE_MODEL": model,
        "QUERY_SERVICE_JUDGE": "claude" if judge else "off",
        "QUERY_SERVICE_JUDGE_MODEL": model,
        "QUERY_SERVICE_ENGINE": "nl2sql",
        "QUERY_SERVICE_MOCK_DATA_ONLY": "true",  # 평가용 DB는 가상 사례 데이터다
        "QUERY_SERVICE_ALLOW_MOCK_SCOPE": "true",  # 실제 엔진 + mock 허용 범위 (이슈 #43)
    }
    with _environment(settings):
        from query_service.service import QueryService
        from query_service.wiring import default_components

        components = default_components()
        # QueryService를 만들 때도 허용 범위 안전장치(#43)가 환경변수를 확인한다.
        # 그래서 값이 걸려 있는 이 안에서 만든다.
        service = QueryService(components)
    if judge and getattr(components, "judge", None) is None:
        raise RuntimeError(
            "Judge를 켰는데 백엔드에 Judge가 조립되지 않았습니다. "
            "QUERY_SERVICE_JUDGE를 지원하는 backend 버전인지 확인하세요."
        )
    if not judge and getattr(components, "judge", None) is not None:
        raise RuntimeError("Judge를 껐는데 백엔드에 Judge가 조립되었습니다.")
    return BackendSystem(name, service)
