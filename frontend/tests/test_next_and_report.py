"""다음 질문 추천·회신 보고서 초안 테스트.  실행: frontend 폴더에서 `pytest tests`"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mock_data import example_questions  # noqa: E402
from next_questions import anchor_scenario, scenario_of, suggest_next  # noqa: E402
from report import build_report, can_add, make_item, same_item  # noqa: E402


def _first_group(target="A"):
    group, qs = next(iter(example_questions(target, show_all=True).items()))
    return group, qs


# ---------- 다음 질문 추천 ----------

def test_suggests_next_turns_in_same_scenario():
    _, qs = _first_group()
    assert suggest_next(qs[0], "A") == qs[1:3]


def test_last_question_has_no_suggestion():
    _, qs = _first_group()
    assert suggest_next(qs[-1], "A") == []


def test_free_text_has_no_suggestion():
    assert suggest_next("평가셋에 없는 자유 질문입니다", "A") == []


def test_clarify_has_no_suggestion():
    _, qs = _first_group()
    assert suggest_next(qs[0], "A", status="CLARIFY") == []


def test_spacing_and_punctuation_ignored():
    _, qs = _first_group()
    assert suggest_next(qs[0].replace(" ", "") + "?", "A") == qs[1:3]


def test_other_target():
    _, qs = _first_group("B123")
    assert suggest_next(qs[0], "B123") == qs[1:3]


def test_follow_up_keeps_scenario_flow():
    # S2: 재질문 선택지(시나리오에 없는 질문)를 고른 뒤에도 S2 흐름을 이어 간다
    asked = ["A 최근 사고 몇 건이야?", "그 사고들에 같은 피해자가 또 나와?",
             "A가 가해자였던 사고만 보여줘", "A가 피보험자로 등장한 사고 보여줘"]
    assert suggest_next(asked, "A") == ["그 피해자 누구야? 다른 사고도 다 보여줘", "이거 조직적으로 한 거 맞지?"]
    assert anchor_scenario(asked, "A") == "S2 반복 사고·역할 교차"


def test_skips_already_asked():
    asked = ["A 청구 건 기본 정보 좀 보여줘", "그래서 총 얼마 받은 거야", "지급은 어떻게 나갔어?"]
    assert suggest_next(asked, "A") == ["사고 나고 돈 받기까지 얼마나 걸렸어", "접수는 사고 바로 했어?"]


def test_every_original_question_is_found():
    for qs in example_questions("A", show_all=True).values():
        for q in qs:
            assert scenario_of(q, "A") is not None


def test_scenario_of():
    group, qs = _first_group()
    assert scenario_of(qs[0], "A") == group


# ---------- 회신 보고서 ----------

ANSWER = {
    "status": "ANSWER",
    "answer": "A는 사고 2건으로 총 1,200,000원을 받았습니다.",
    "table": {"columns": ["사고번호", "순액"], "rows": [["X-1", 700000], ["X-2", 500000]]},
    "evidence": {
        "applied_rules": ["순액 = 지급 - 환입"],
        "scope": {"요청 대상자": "A", "기간": "2024.01~2024.12"},
        "row_count": 2,
        "validation": [{"check": "합계 일치", "result": "통과"}],
        "sql": "SELECT 1",
    },
    "request_id": "req-001",
}
BLOCK = {"status": "BLOCK", "message": "범위 밖 정보(신용정보) 요청입니다.", "reason_code": "OUT_OF_SCOPE"}
CLARIFY = {"status": "CLARIFY", "message": "어느 기준인지 골라 주세요.", "clarify_options": ["가", "나"]}


def test_can_add():
    assert can_add(ANSWER) and can_add(BLOCK)
    assert not can_add(CLARIFY)


def test_normalize_keeps_reason_and_request_id():
    from client import normalize
    r = normalize({"status": "BLOCK", "message": "x", "reason_code": "OUT_OF_SCOPE", "request_id": "r1"})
    assert r["reason_code"] == "OUT_OF_SCOPE" and r["request_id"] == "r1"
    assert normalize({"status": "ANSWER"})["reason_code"] is None


def test_same_item():
    a = make_item("총 얼마?", ANSWER)
    b = make_item("총 얼마?", ANSWER)
    assert same_item(a, b)


def test_report_sections():
    items = [make_item("총 얼마 받았어?", ANSWER, "S1"), make_item("연체 있었어?", BLOCK)]
    md = build_report(items, "A", "sess1", "REQ-7")
    assert "## 1. 확인된 사항" in md and "## 2. 제공하지 않은 항목" in md
    assert "700,000" in md                      # 천 단위 쉼표
    assert "순액 = 지급 - 환입" in md            # 근거
    assert "[OUT_OF_SCOPE]" in md and "차단" in md
    assert "REQ-7" in md and "req-001" in md
    assert "SELECT 1" not in md                  # SQL은 보고서에 넣지 않음


def test_blocked_question_not_exported():
    blocked = make_item("홍길동 010-1234-5678 사고 다 보여줘", {"status": "BLOCK", "message": "x", "reason_code": "BLOCK_PII"})
    abstain = make_item("사기 확률 몇 퍼센트야?", {"status": "ABSTAIN", "message": "y"})
    md = build_report([blocked, abstain], "A")
    assert "홍길동" not in md and "010-1234-5678" not in md
    assert "차단된 요청 (질문 원문 생략)" in md
    assert "사기 확률 몇 퍼센트야?" in md        # 보류(ABSTAIN)는 질문을 그대로 둠


def test_report_escapes_pipe():
    resp = dict(ANSWER, table={"columns": ["a|b"], "rows": [["x|y"]]})
    md = build_report([make_item("q", resp)], "A")
    assert "a\\|b" in md and "x\\|y" in md


def test_empty_report():
    md = build_report([], "A")
    assert "담은 항목이 없습니다" in md


# ---------- v3: 사유 코드, 오류 처리 ----------

def test_reason_label():
    from reason_codes import reason_label
    assert reason_label("BLOCK_PERSON_TARGETING") == "연루자 특정 시도 (BLOCK_PERSON_TARGETING)"
    assert reason_label("NEW_CODE") == "NEW_CODE"
    assert reason_label(None) is None


def test_report_shows_reason_label():
    resp = {"status": "BLOCK", "message": "x", "reason_code": "BLOCK_PII"}
    md = build_report([make_item("이름 알려줘", resp)], "A")
    assert "[연루자 식별정보 요청 · BLOCK_PII]" in md


class _Resp:
    def __init__(self, code, body=None, bad_json=False):
        self.status_code, self._body, self._bad = code, body, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not json")
        return self._body


def _ask_with(monkeypatch, fake_post):
    import requests

    import client
    monkeypatch.setattr(client, "API_URL", "http://test/query")
    monkeypatch.setattr(requests, "post", fake_post)
    return client.ask("s1", "질문", "A")


def test_ask_422_friendly(monkeypatch):
    r = _ask_with(monkeypatch, lambda *a, **k: _Resp(422, {"detail": []}))
    assert r["status"] == "ERROR" and "500자" in r["message"]


def test_ask_500_uses_backend_message(monkeypatch):
    r = _ask_with(monkeypatch, lambda *a, **k: _Resp(500, {"status": "ERROR", "message": "내부 오류입니다."}))
    assert r["status"] == "ERROR" and r["message"] == "내부 오류입니다."


def test_ask_connection_error(monkeypatch):
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError()
    r = _ask_with(monkeypatch, boom)
    assert r["status"] == "ERROR" and "연결할 수 없습니다" in r["message"]


def test_ask_ok(monkeypatch):
    r = _ask_with(monkeypatch, lambda *a, **k: _Resp(200, {"status": "ANSWER", "answer": "ok", "reason_code": None}))
    assert r["status"] == "ANSWER" and r["answer"] == "ok"


def test_returned_row_count_and_truncation_survive_export():
    from client import normalize

    resp = normalize({**ANSWER, "evidence": {**ANSWER["evidence"], "truncated": True}})
    item = make_item("합성 지급 건수", resp)
    report = build_report([item], "9000101")
    assert "반환 행 수: 2 (행 수 상한으로 결과 일부만 반환)" in report
    assert normalize(ANSWER)["evidence"]["truncated"] is False
