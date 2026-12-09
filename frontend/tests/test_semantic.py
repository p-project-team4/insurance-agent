"""조회 근거(evidence.semantic + Query IR) 표시 테스트."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from client import normalize  # noqa: E402
from mock_data import mock_answer  # noqa: E402
from report import _evidence_md  # noqa: E402
from semantic import (PASSED, REFERENCED, applied_rules, engine_rules, escape_markdown_tilde,  # noqa: E402
                      ir_dimensions, query_conditions, semantic_evidence, time_basis_text)  # noqa: E402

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
    assert c["기간 기준"] == "사고발생월"
    assert c["기간 해석"] == "데이터 기준월(2020.06)을 기준으로 계산"


def test_applied_rules_groups():
    r = applied_rules(RESP)
    assert r[REFERENCED] == ["사고 건수와 보험금 청구 건수를 구분하여 집계합니다."]
    assert r["기본 적용 조건"][0].startswith("기간 기준이 명시되지 않아")
    assert r[PASSED] == ["조사 대상 일치", "조회 기간 해석 완료", "지원하는 지표 및 차원"]
    assert REFERENCED == "해석 시 참고한 업무 규칙" and PASSED == "해석 제약 조건 통과"


def test_unknown_ids_shown_as_is():
    resp = {"evidence": {"semantic": {"semantic_rules": ["new_rule"], "time_basis": "something_new"}}}
    assert applied_rules(resp) == {REFERENCED: ["new_rule"]}
    assert dict(query_conditions(resp)) == {"기간 해석": "something_new"}


def test_time_basis_texts():
    assert time_basis_text("explicit") == "질문에 기간이 명시되어 그대로 사용"
    assert time_basis_text("previous_ir") == "마지막 성공 조회의 기간을 이어받음"
    assert time_basis_text("current_date=2026-12-05") == "오늘 날짜(2026-12-05)를 기준으로 계산"
    assert (
        time_basis_text("available_range=2018-06..2020-06")
        == "가용 데이터 전체 범위(2018.06 ~ 2020.06) 적용"
    )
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


def test_dimensions_and_group_by_merged():
    ir = {"subject": "A", "group_by": ["payment_month"], "dimensions": ["accident_month", "payment_month"]}
    assert ir_dimensions(ir) == ["payment_month", "accident_month"]
    c = dict(query_conditions({"evidence": {"query_ir": ir}}))
    assert c["묶는 기준"] == "지급월, 사고발생월"
    assert ir_dimensions(None) == [] and ir_dimensions({"dimensions": "bad"}) == []


def test_ir_only_keeps_conditions_hides_rules():
    """semantic 없이 Query IR만 있으면 조회 조건은 보이고 해석 규칙·기간 해석은 없다."""
    resp = {"evidence": {"query_ir": RESP["evidence"]["query_ir"]}}
    c = dict(query_conditions(resp))
    assert c["조사 대상"] == "A (피보험자)" and "기간 해석" not in c
    assert applied_rules(resp) == {}


def test_engine_rules_drop_semantic_ids():
    resp = {"evidence": {"applied_rules": ["금액 천원 단위", "distinguish_accident_claim", "period_required", "custom_id"],
                         "semantic": {"semantic_rules": ["distinguish_accident_claim"], "constraint_rules": ["period_required"]}}}
    assert engine_rules(resp) == ["금액 천원 단위", "custom_id"]
    md = _evidence_md(resp["evidence"], None)
    assert "distinguish_accident_claim" not in md and "금액 천원 단위" in md


def test_mock_ir_table_rules_consistent():
    """mock 예시: group_by 차원은 카탈로그에 있고 표에 그 열이 있으며, 규칙은 지표의 rule_refs 안에 있다."""
    from semantic import DIMENSION_NAMES
    rule_refs = {"accident_count": {"distinguish_accident_claim", "role_population"},
                 "claim_count": {"distinguish_accident_claim", "distinguish_accident_and_claim_report_month", "role_population"},
                 "paid_amount_sum": {"payment_attribution_scope", "role_population"}}
    for q in ("A 최근 사고 몇 건이야?", "지급은 어떻게 나갔어?"):
        r = normalize(mock_answer(q, "A"))
        ir, sem = r["evidence"]["query_ir"], r["evidence"]["semantic"]
        for d in ir_dimensions(ir):
            assert d in DIMENSION_NAMES and DIMENSION_NAMES[d] in r["table"]["columns"]
        allowed = set().union(*(rule_refs[m] for m in ir["metrics"]))
        assert set(sem["semantic_rules"]) <= allowed
        assert len(r["table"]["rows"]) == r["evidence"]["row_count"]
        assert not set(engine_rules(r)) & set(sem["semantic_rules"] + sem["constraint_rules"])


def test_escape_markdown_tilde_prevents_gfm_strikethrough_on_notices():
    partial_msg = (
        "요청 기간(2018.01~2018.12) 중 실제 데이터가 존재하는 구간(2018.07~2018.12, "
        "전체 데이터 범위: 2018.07~2020.06)만 집계했습니다."
    )
    out_of_range_msg = (
        "요청한 기간(2025.01~2025.12)은 조회 가능한 데이터 기간(2018.07~2020.06) 밖입니다."
    )
    full_range_basis = time_basis_text("available_range=2018-07..2020-06")
    recent_basis = time_basis_text("data_reference_month=2020-06")

    for text in (partial_msg, out_of_range_msg, full_range_basis, recent_basis):
        escaped = escape_markdown_tilde(text)
        # Every '~' is preceded by '\', so GFM never pairs two unescaped '~' into <del>.
        assert escaped.count("~") == escaped.count("\\~")
        # Idempotent if applied more than once
        assert escape_markdown_tilde(escaped) == escaped

    assert escape_markdown_tilde(None) == ""
    assert escape_markdown_tilde("") == ""
