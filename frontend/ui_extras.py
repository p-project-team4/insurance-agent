"""app.py에 붙이는 화면 조각: 다음 질문 추천 버튼, 보고서에 추가 버튼, 회신 보고서 초안 패널."""

from __future__ import annotations

from typing import Callable

import streamlit as st

from next_questions import anchor_scenario, suggest_next
from report import build_report, can_add, make_item, same_item

REPORT_KEY = "report_items"


def init_report_state() -> None:
    if REPORT_KEY not in st.session_state:
        st.session_state[REPORT_KEY] = []


def clear_report() -> None:
    """새 조사·대상자 변경 시 reset()에서 같이 부른다."""
    st.session_state[REPORT_KEY] = []


def render_next_questions(asked: list[str], resp: dict, target: str,
                          on_pick: Callable[[str], None], key: str, disabled: bool = False) -> None:
    """마지막 답변 아래에 다음 턴 질문을 버튼으로 띄운다. 누르면 on_pick(질문)을 부른다."""
    nexts = suggest_next(asked, target, resp.get("status"))
    if not nexts:
        return
    st.caption("다음으로 확인할 만한 질문")
    cols = st.columns(len(nexts))
    for i, (col, q) in enumerate(zip(cols, nexts)):
        col.button(f"→ {q}", key=f"next_{key}_{i}", on_click=on_pick, args=(q,),
                   width="stretch", disabled=disabled)


def render_add_to_report(asked: list[str], resp: dict, target: str, key: str) -> None:
    """응답 아래 '보고서에 추가' 버튼. 이미 담았으면 '담음'으로 표시.

    asked: 이 응답까지의 질문 목록. 마지막이 이 응답의 질문이다.
    """
    init_report_state()
    if not asked or not can_add(resp):
        return
    item = make_item(asked[-1], resp, anchor_scenario(asked, target))
    items = st.session_state[REPORT_KEY]
    if any(same_item(item, it) for it in items):
        st.caption("✓ 보고서에 담음")
        return

    def _add():
        st.session_state[REPORT_KEY].append(item)

    st.button("＋ 보고서에 추가", key=f"add_{key}", on_click=_add)


def _remove(i: int) -> None:
    items = st.session_state[REPORT_KEY]
    if 0 <= i < len(items):
        items.pop(i)


def render_report_panel(target: str, session_id: str | None) -> None:
    """회신 보고서 초안: 담은 항목 목록(빼기), 미리보기, 마크다운 다운로드."""
    init_report_state()
    items = st.session_state[REPORT_KEY]
    if not items:
        st.caption("답변 아래 '보고서에 추가'를 누르면 여기에 쌓입니다. 확인된 사항과 제공하지 않은 항목을 나눠 정리합니다.")
        return

    # 요청 번호는 보고서에만 들어가므로 여기서 입력한다 (위젯이 안 보일 때도 값이 남도록 따로 보관)
    st.session_state.setdefault("_request_no_input", st.session_state.get("request_no", ""))
    st.text_input("요청 번호", key="_request_no_input", placeholder="보험사 SIU 요청 번호 (예: SIU-2026-0412)",
                  on_change=lambda: st.session_state.update(request_no=st.session_state._request_no_input))
    tab_preview, tab_items = st.tabs(["미리보기", "담은 항목"])
    with tab_items:
        for i, it in enumerate(items):
            c1, c2 = st.columns([5, 1], vertical_alignment="center")
            c1.markdown(f"`{it['status']}` {it['question']}")
            c2.button("✕", key=f"rm_report_{i}", on_click=_remove, args=(i,), help="보고서에서 빼기",
                      width="stretch")
        st.caption("차단된 요청은 질문 원문 없이 사유만 들어가고, SQL은 넣지 않습니다.")

    md = build_report(items, target, session_id, st.session_state.get("request_no") or None)
    with tab_preview:
        with st.container(height=420):
            st.markdown(md)

    c1, c2 = st.columns(2)
    c1.download_button("마크다운 다운로드", md, file_name=f"회신초안_{target}.md",
                       mime="text/markdown", width="stretch")
    c2.button("전체 비우기", on_click=clear_report, width="stretch")
