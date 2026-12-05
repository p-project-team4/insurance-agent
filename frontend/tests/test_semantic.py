"""조회 근거(evidence.semantic + Query IR) 표시 테스트."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from client import normalize  # noqa: E402
from mock_data import mock_answer  # noqa: E402
from semantic import applied_rules, query_conditions, semantic_evidence, time_basis_text  # noqa: E402

RESP = {
    "status": "ANSWER",
    "evidence": {
        "query_ir": {"subject": "A", "role": "insured", "metrics": ["claim_count"],
                     "period": {"start": "2020-04", "end": "2020-06", "date_type": "accident_month"}, "group_by": []},
        "semantic": {"semantic_rules": ["distinguish_accident_claim"],
                     "default_rules": ["default_time_dimension", "relative_time_reference"],
                     "constraint_rules": ["subject_matches_target", "period_required", "supported_catalog_ids"],
                     "time_basis": "data_reference_month=2020-06"},
    },
}


def test_query_conditions_like_mockup():
    c = dict(query_conditions(RESP))
    assert c["조사 대상"] == "A (피보험자)"
    assert c["조회 지표"] == "보험금 청구 건수"
    assert c["조회 기간"] == "2020.04 ~ 2020.06"
    assert c["집계 기준"] == "사고발생월"
    assert c["기간 해석"] == "데이터 기준월(2020.06)을 기준으로 계산"


def test_applied_rules_groups():
    r = applied_rules(RESP)
    assert r["업무 의미 규칙"] == ["사고 건수와 보험금 청구 건수를 구분하여 집계합니다."]
    assert r["기본 적용 조건"][0].startswith("기간 기준이 명시되지 않아")
    assert r["제약 조건 검증"] == ["조사 대상 일치", "유효한 조회 기간", "지원하는 지표 및 차원"]


def test_unknown_ids_shown_as_is():
    resp = {"evidence": {"semantic": {"semantic_rules": ["new_rule"], "time_basis": "something_new"}}}
    assert applied_rules(resp) == {"업무 의미 규칙": ["new_rule"]}
    assert dict(query_conditions(resp)) == {"기간 해석": "something_new"}


def test_time_basis_texts():
    assert time_basis_text("explicit") == "질문에 기간이 명시되어 그대로 사용"
    assert time_basis_text("previous_ir") == "이전 질문의 조회 기간을 이어받음"
    assert time_basis_text("current_date=2026-12-05") == "오늘 날짜(2026-12-05)를 기준으로 계산"
    assert time_basis_text(None) is None


def test_empty_when_no_semantic():
    resp = {"evidence": {}}
    assert applied_rules(resp) == {} and query_conditions(resp) == []
    assert semantic_evidence(resp)["time_basis"] is None


def test_normalize_keeps_semantic():
    r = normalize({"status": "ANSWER", "evidence": {"semantic": {"semantic_rules": "one", "time_basis": "explicit"}}})
    assert r["evidence"]["semantic"] == {"semantic_rules": ["one"], "default_rules": [], "constraint_rules": [], "time_basis": "explicit"}
    assert normalize({"status": "ANSWER"})["evidence"]["semantic"] is None
    assert normalize({"status": "ANSWER", "evidence": {"semantic": "bad"}})["evidence"]["semantic"] is None


def test_mock_recent_question_has_basis():
    r = normalize(mock_answer("A 최근 사고 몇 건이야?", "A"))
    c = dict(query_conditions(r))
    assert c["조회 지표"] == "보험 사고 건수, 보험금 청구 건수"
    assert c["기간 해석"] == "데이터 기준월(2024.12)을 기준으로 계산"
    assert "기본 적용 조건" in applied_rules(r)
