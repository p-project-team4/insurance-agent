"""조사 워크벤치 화면 조각: 요청 건 바, 처리 과정, 해석 결과, 조회 이력.

모두 이미 받은 응답과 대화 기록만 쓴다 (백엔드 추가 호출·LLM 호출 없음).
"""

from __future__ import annotations

from typing import Callable

import streamlit as st

from reason_codes import reason_label
from semantic import (
    PASSED,
    REFERENCED,
    REFERENCED_NOTE,
    applied_rules,
    escape_markdown_tilde,
    query_conditions,
    semantic_evidence,
)
from views import STAGES, history_rows, pipeline_stages

STATUS_KO = {"ANSWER": "답변", "CLARIFY": "재질문", "BLOCK": "차단", "ABSTAIN": "보류", "ERROR": "오류"}
_STATUS_COLOR = {"ANSWER": "green", "CLARIFY": "orange", "BLOCK": "red", "ABSTAIN": "gray", "ERROR": "red"}
_STATE_STYLE = {
    "통과": ":green[**✓ 통과**]",
    "통과(추정)": ":green[✓ 통과] :gray[(추정)]",
    "확인 필요": ":orange[**! 확인 필요**]",
    "재질문": ":orange[**? 재질문**]",
    "차단": ":red[**✕ 차단**]",
    "보류": ":gray[**‖ 보류**]",
    "확인 불가": ":gray[**확인 불가**]",
    "진행 안 함": ":gray[진행 안 함]",
}


def status_chip(status: str | None) -> str:
    color = _STATUS_COLOR.get(status, "gray")
    return f":{color}-background[{STATUS_KO.get(status, status or '-')}]"


def render_request_bar(target: str, messages: list[dict], report_count: int, is_mock: bool) -> None:
    """상단 요청 건 바. 사고·청구 건수 같은 조회 값은 넣지 않는다 (백엔드에서 받지 않기로 함)."""
    rows = history_rows(messages)
    last = rows[-1]["status"] if rows else None
    withheld = sum(r["status"] in ("BLOCK", "ABSTAIN") for r in rows)
    state = "대기" if not rows else "회신 준비" if report_count else "조사 중"

    with st.container(border=True):
        head, req = st.columns([3, 2], vertical_alignment="center")
        with head:
            st.markdown("#### 🔎 조사 워크벤치")
            st.caption("요청 대상자에 대해 자연어로 질문하면 조회 결과와 근거·제약을 함께 보여줍니다. "
                       "사기 여부·지급 여부는 판단하지 않습니다."
                       + (" · 지금은 mock 응답이라 숫자는 모두 예시 값입니다." if is_mock else ""))
        with req:
            st.text_input("요청 번호", key="request_no", placeholder="예: SIU-2024-001",
                          help="보험사 SIU 요청 번호. 회신 보고서에 들어갑니다.")
        c1, c2, c3, c4, c5, c6 = st.columns(6)
        c1.metric("요청 대상자", target or "-")
        c2.metric("조사 상태", state)
        c3.metric("질문 수", len(rows))
        c4.metric("마지막 처리", STATUS_KO.get(last, "-") if last else "-")
        c5.metric("차단·보류", withheld)
        c6.metric("보고서 항목", report_count)


def render_pipeline(resp: dict) -> None:
    """처리 과정: 요청 이해 → 데이터 조회 → 답변 검증. 응답에 근거가 있는 단계만 확정해서 보여준다."""
    stages = pipeline_stages(resp)
    st.markdown("**처리 과정**")
    for col, stage in zip(st.columns(len(STAGES)), stages):
        with col:
            st.caption(stage["name"])
            st.markdown(_STATE_STYLE.get(stage["state"], stage["state"]))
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
        st.markdown("**해석된 조회 조건**")
        st.markdown(
            "\n".join(
                f"| {k} | {escape_markdown_tilde(v)} |"
                for k, v in [("항목", "내용"), ("---", "---")] + conditions
            )
        )
    if rules:
        st.markdown("**해석 규칙**")
        for group, lines in rules.items():
            st.caption(f"{group} · {REFERENCED_NOTE}" if group == REFERENCED else group)
            if group == PASSED:
                st.markdown("  \n".join(f":green[✓] {line}" for line in lines))  # 한 줄에 하나씩
            else:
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
            c1, c2 = st.columns([4, 1.3], vertical_alignment="center")
            with c1:
                st.markdown(f"{status_chip(r['status'])} {escape_markdown_tilde(r['question'] or '')}")
                meta = [x for x in (r["at"], reason_label(r["reason_code"]),
                                    f"요청 ID {r['request_id']}" if r["request_id"] else None) if x]
                if meta:
                    st.caption(" · ".join(meta))
            c2.button("근거", key=f"hist_{r['idx']}", on_click=on_select, args=(r["idx"],), width="stretch")