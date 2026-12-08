"""조사 워크벤치 화면 조각: 상단 바, 처리 과정, 해석 결과, 조회 이력.

모두 이미 받은 응답과 대화 기록만 쓴다 (백엔드 추가 호출·LLM 호출 없음).
"""

from __future__ import annotations

from html import escape
from typing import Callable

import streamlit as st

from reason_codes import reason_label
from semantic import (
    PASSED,
    REFERENCED,
    REFERENCED_NOTE,
    applied_rules,
    query_conditions,
    semantic_evidence,
)
from theme import kv_table, section, stage_box
from views import STAGES, card_question, history_rows, pipeline_stages

STATUS_KO = {"ANSWER": "답변", "CLARIFY": "재질문", "BLOCK": "차단", "ABSTAIN": "보류", "ERROR": "오류"}
_STATUS_COLOR = {"ANSWER": "green", "CLARIFY": "orange", "BLOCK": "red", "ABSTAIN": "gray", "ERROR": "red"}


def status_chip(status: str | None) -> str:
    color = _STATUS_COLOR.get(status, "gray")
    return f":{color}-background[{STATUS_KO.get(status, status or '-')}]"


def request_summary(messages: list[dict], report_count: int) -> dict:
    """상단 상태 줄 값. 사고·청구 건수 같은 조회 값은 넣지 않는다 (백엔드에서 받지 않기로 함)."""
    rows = history_rows(messages)
    return {
        "state": "대기" if not rows else "회신 준비" if report_count else "조사 중",
        "questions": len(rows),
        "withheld": sum(r["status"] in ("BLOCK", "ABSTAIN") for r in rows),
        "report": report_count,
    }


def render_header(target: str, session_id: str, messages: list[dict], report_count: int, is_mock: bool) -> None:
    """상단 바: 제목·모드·대상자, 요청 번호 입력, 한 줄 상태와 판단하지 않는다는 안내."""
    s = request_summary(messages, report_count)
    head, req = st.columns([5, 2], vertical_alignment="center")
    with head:
        mode = "mock 응답 (예시 값)" if is_mock else "실제 엔진"
        st.markdown(f'<div class="hbar"><div><span class="t">SIU 조사 지원 워크벤치</span>'
                    f'<span class="tag">{escape(mode)}</span></div>'
                    f'<div>대상자 <b>{escape(target or "-")}</b></div></div>', unsafe_allow_html=True)
    with req:
        st.text_input("요청 번호", key="request_no", placeholder="요청 번호 (예: SIU-2026-0412)",
                      label_visibility="collapsed", help="보험사 SIU 요청 번호. 회신 보고서에 들어갑니다.")
    st.markdown(f'<div class="sline"><div>세션 <b>{escape(session_id[:8])}</b> · 조사 상태 <b>{s["state"]}</b>'
                f' · 질의 <b>{s["questions"]}</b>건 · 차단·보류 <b>{s["withheld"]}</b>건'
                f' · 보고서 <b>{s["report"]}</b>건</div>'
                f'<div class="r">조회 결과·해석 근거·한계만 제공하며 보험사기 및 지급 여부는 판단하지 않습니다.</div></div>',
                unsafe_allow_html=True)


def render_pipeline(resp: dict) -> None:
    """처리 과정: 요청 이해 → 데이터 조회 → 답변 검증. 응답에 근거가 있는 단계만 확정해서 보여준다."""
    stages = pipeline_stages(resp)
    st.markdown(section("처리 파이프라인"), unsafe_allow_html=True)
    for col, stage in zip(st.columns(len(STAGES)), stages):
        col.markdown(stage_box(stage["name"], stage["state"]), unsafe_allow_html=True)
    states = {s["state"] for s in stages}
    if resp.get("status") == "ERROR":
        st.caption("응답을 받지 못해 백엔드가 어느 단계까지 처리했는지 알 수 없습니다.")
    elif states == {"확인 불가"}:
        status_ko = STATUS_KO.get(resp.get("status"), resp.get("status"))
        code = resp.get("reason_code")
        if code:  # 사유 코드는 있는데 단계 구분 목록에 없는 새 코드
            st.caption(f"처리 결과는 {status_ko}입니다. 사유 코드({code})가 화면의 단계 구분 목록에 없어 "
                       "어느 단계에서 멈췄는지는 표시하지 않습니다.")
        else:
            st.caption(f"처리 결과는 {status_ko}이지만, 응답에 사유 코드가 없어 "
                       "어느 단계에서 멈췄는지는 확인되지 않습니다.")
    elif "통과(추정)" in states:
        st.caption("(추정): 그 단계의 근거(해석 결과·실행 SQL·검증 항목)가 응답에 없어 최종 처리 상태로 미루어 본 것입니다.")


def render_query_basis(resp: dict) -> None:
    """조회 근거: 해석된 조회 조건과 해석 규칙을 먼저 보여주고, 규칙 id는 펼쳐서 확인."""
    conditions = query_conditions(resp)
    rules = applied_rules(resp)
    if not conditions and not rules:
        return
    if conditions:
        st.markdown(section("해석된 조회 조건") + kv_table(conditions), unsafe_allow_html=True)
    if rules:
        st.markdown(section("해석 규칙 (Semantic Layer)"), unsafe_allow_html=True)
        for group, lines in rules.items():
            if group == PASSED:
                st.markdown(f'<div style="font-size:13px;color:#475467;margin-top:4px">{escape(group)}</div>'
                            + "".join(f'<span class="cchip">✓ {escape(line)}</span>' for line in lines),
                            unsafe_allow_html=True)
            else:
                st.caption(f"{group} · {REFERENCED_NOTE}" if group == REFERENCED else group)
                st.markdown("\n".join(f"- {line}" for line in lines))
    sem = semantic_evidence(resp)
    if any(sem[k] for k in ("semantic_rules", "default_rules", "constraint_rules")) or sem["time_basis"]:
        with st.expander("상세 규칙 ID 보기"):
            for label, key in ((REFERENCED, "semantic_rules"), ("기본 적용 조건", "default_rules"),
                               (PASSED, "constraint_rules")):
                if sem[key]:
                    st.markdown(f"{label}: " + ", ".join(f"`{r}`" for r in sem[key]))
            if sem["time_basis"]:
                st.markdown(f"기간 해석 기준: `{sem['time_basis']}`")


def render_history(messages: list[dict], on_select: Callable[[int], None]) -> None:
    """조회 이력: 최근 질문부터. "근거"를 누르면 근거 탭에 그 답변이 보인다."""
    rows = history_rows(messages)
    if not rows:
        st.caption("질문을 보내면 시각·처리 상태·사유·요청 ID가 여기에 쌓입니다.")
        return
    st.caption("최근 질문부터 보입니다. '근거'를 누른 뒤 근거 탭에서 확인하세요.")
    for r in reversed(rows):
        with st.container(border=True):
            c1, c2 = st.columns([5, 1], vertical_alignment="center")
            with c1:
                st.markdown(f"{status_chip(r['status'])} {card_question(r['question'], r['status'])}")
                meta = [x for x in (r["at"], reason_label(r["reason_code"]),
                                    f"요청 ID {r['request_id']}" if r["request_id"] else None) if x]
                if meta:
                    st.caption(" · ".join(meta))
            c2.button("근거", key=f"hist_{r['idx']}", on_click=on_select, args=(r["idx"],), width="stretch")