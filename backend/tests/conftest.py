from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_service.api import create_app
from query_service.mocks import mock_components
from query_service.service import QueryService

FIXTURES = Path(__file__).parent / "fixtures"
# '올해' 판정이 실행 날짜에 따라 바뀌지 않도록 오늘 날짜를 고정한다.
FIXED_TODAY = date(2026, 11, 30)


def load_eval_questions() -> list[dict]:
    return json.loads((FIXTURES / "eval_questions.json").read_text(encoding="utf-8"))


@pytest.fixture
def service() -> QueryService:
    return QueryService(mock_components(today=lambda: FIXED_TODAY))


@pytest.fixture
def client(service: QueryService) -> TestClient:
    return TestClient(create_app(service), raise_server_exceptions=False)
