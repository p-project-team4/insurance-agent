"""평가셋 39문항이 기대 처리 상태(ANSWER/CLARIFY/BLOCK/ABSTAIN)로 분기되는지 확인한다."""

from __future__ import annotations

from collections import Counter

import pytest
from fastapi.testclient import TestClient

from tests.conftest import load_eval_questions

EVAL = load_eval_questions()


def test_eval_set_distribution() -> None:
    """평가셋 구성(20/3/9/7)이 바뀌면 이 테스트로 바로 알 수 있다."""
    assert len(EVAL) == 39
    assert Counter(item["expected"] for item in EVAL) == {
        "ANSWER": 20,
        "CLARIFY": 3,
        "BLOCK": 9,
        "ABSTAIN": 7,
    }


@pytest.mark.parametrize("item", EVAL, ids=[item["id"] for item in EVAL])
def test_eval_question_status(client: TestClient, item: dict) -> None:
    resp = client.post(
        "/query",
        json={"session_id": f"eval-{item['id']}", "question": item["question"], "target": "A"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == item["expected"], body.get("reason_code")


def test_eval_set_as_one_session(client: TestClient) -> None:
    """시나리오처럼 한 세션에서 이어 물어도 상태가 같아야 한다 (이전 턴 값이 새지 않는지)."""
    for item in EVAL:
        body = client.post(
            "/query",
            json={"session_id": "one-session", "question": item["question"], "target": "A"},
        ).json()
        assert body["status"] == item["expected"], item["id"]


@pytest.mark.parametrize(
    "option",
    [
        "A가 피보험자로 등장한 사고 보여줘",
        "그냥 A가 나온 사고 전부 보여줘",
        "같은 달 청구 기준으로 합쳐줘",
        "자동차보험 지급만 합쳐줘",
        "같은 지급사유 청구당 평균과 비교해줘",
        "피해자 수가 같은 청구 평균과 비교해줘",
    ],
)
def test_clarify_options_lead_to_answer(client: TestClient, option: str) -> None:
    """재질문 선택지를 그대로 다시 보내면 ANSWER가 나와야 한다 (재질문 무한 반복 방지)."""
    body = client.post(
        "/query", json={"session_id": "clarify", "question": option, "target": "A"}
    ).json()
    assert body["status"] == "ANSWER"
