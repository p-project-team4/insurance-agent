"""보험 조사 지원 시스템 UI (Streamlit).

실행: streamlit run app.py
백엔드 연결: API_URL=http://localhost:8000/query streamlit run app.py
"""

import json
from datetime import datetime

import pandas as pd
import streamlit as st

from client import API_URL, QUESTION_MAX_LEN, ask, new_session_id
from mock_data import example_questions, is_valid_target
from reason_codes import reason_label
from semantic import engine_rules, escape_markdown_tilde
from views import link_rows, result_views, timeline_events, timeline_legend
from workbench import render_history, render_pipeline, render_query_basis, render_request_bar
from ui_extras import (clear_report, init_report_state, render_add_to_report,
                       render_next_questions, render_report_panel)

st.set_page_config(page_title="보험 조사 지원", page_icon="🔎", layout="wide")

# 시연용 요청 대상자 (모의DB에 있는 숫자 가명 차주번호 join_sn). README "시연용 요청 대상자" 참고.
DEMO_TARGET = "9000101"

STATUS_STYLE = {
    "ANSWER": ("답변", "green"),
    "CLARIFY": ("재질문", "orange"),
    "BLOCK": ("차단", "red"),
    "ABSTAIN": ("보류", "gray"),
    "ERROR": ("오류", "red"),
}
EMPTY_REASON = {
    "NO_DATA_IN_RANGE": "조회 기간이 데이터 범위 밖이라 결과가 없습니다. '없음'으로 해석하면 안 됩니다.",
    "NO_MATCH": "조건에 맞는 데이터가 없습니다.",
}


# ---------------- 상태 ----------------
def reset():
    st.session_state.session_id = new_session_id()
    st.session_state.messages = []  # {"role": "user"/"assistant", "text" or "resp"}
    st.session_state.selected = None  # 근거 패널에 보여줄 응답 번호
    st.session_state.pending = None  # 버튼으로 들어온 질문
    clear_report()  # 회신 보고서 초안도 새 조사와 함께 비움
    st.session_state.pop("request_no", None)  # 요청 번호도 새 조사와 함께 비움


if "session_id" not in st.session_state:
    reset()
init_report_state()


def on_target_change():
    """요청 대상자가 바뀌면 새 조사로 본다: 대화, 근거, 세션 ID를 모두 새로 만든다."""
    reset()


def pick_question(question: str):
    """버튼(다음 질문 추천)으로 고른 질문을 다음 실행에서 보낸다. 예시 질문 버튼과 같은 방식."""
    st.session_state.pending = question


def asked_until(idx: int) -> list[str]:
    """idx번 메시지까지 사용자가 한 질문 목록 (오래된 순)."""
    return [m["text"] for m in st.session_state.messages[: idx + 1] if m["role"] == "user"]


def select_answer(idx: int):
    """조회 이력에서 고른 답변을 근거 탭에 보여준다."""
    st.session_state.selected = idx


def send(question: str):
    st.session_state.messages.append({"role": "user", "text": question})
    with st.spinner("조회 중..."):
        resp = ask(st.session_state.session_id, question, st.session_state.target.strip())
    st.session_state.messages.append({"role": "assistant", "resp": resp, "at": datetime.now().strftime("%H:%M:%S")})
    st.session_state.selected = len(st.session_state.messages) - 1


# ---------------- 사이드바 ----------------
with st.sidebar:
    st.header("조사 설정")
    st.text_input("요청 대상자 (가명 ID)", value=DEMO_TARGET, key="target", on_change=on_target_change,
                  help="영문·숫자·한글·-·_ 1~20자. 바꾸면 새 조사로 시작합니다.")
    target_ok = is_valid_target(st.session_state.target)
    if not target_ok:
        st.error("대상자 ID는 영문·숫자·한글·-·_ 1~20자로 입력하세요.")
    elif API_URL and not st.session_state.target.strip().isdigit():
        st.warning("실제 엔진은 숫자 가명 ID(가명 차주번호)만 조회할 수 있습니다.")
    if st.button("새 조사 시작", width="stretch"):
        reset()
        st.rerun()
    st.caption(f"세션: `{st.session_state.session_id}`")
    st.caption("모드: " + (f"API 연결 (`{API_URL}`)" if API_URL else "mock 응답 (예시 값)"))

    st.divider()
    show_all = st.toggle("평가셋 전체 39문항 보기 (개발용)", key="show_all")
    st.subheader("평가셋 전체 질문" if show_all else "자주 쓰는 조회")
    for group, questions in example_questions(st.session_state.target, show_all).items():
        with st.expander(group):
            for i, q in enumerate(questions):
                if st.button(q, key=f"ex_{int(show_all)}_{group}_{i}", width="stretch", disabled=not target_ok):
                    st.session_state.pending = q


# ---------------- 화면 그리기 ----------------
def status_badge(status: str) -> str:
    label, color = STATUS_STYLE[status]
    return f":{color}-background[**{label}** {status}]"


def unique_columns(columns: list) -> list:
    """백엔드가 같은 이름의 컬럼을 보내도 표가 깨지지 않게 '이름 (2)'처럼 바꾼다.

    처음 나온 이름은 그대로 두고, 겹치는 컬럼만 원래 컬럼 이름이나
    이미 붙인 이름과 겹치지 않는 번호를 붙인다.
    """
    names = [str(c) for c in columns]
    used = set(names)  # 원래 이름은 모두 예약해서, 새로 붙인 이름과 겹치지 않게 함
    seen, out = set(), []
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append(name)
            continue
        n = 2
        while f"{name} ({n})" in used:
            n += 1
        new_name = f"{name} ({n})"
        used.add(new_name)
        out.append(new_name)
    return out


def fix_mixed_columns(df: pd.DataFrame) -> pd.DataFrame:
    """한 열에 글자와 숫자가 섞여 있으면 그 열만 글자로 바꾼다.

    섞인 열은 표 변환(Arrow)에 실패해 터미널에 경고가 계속 찍힌다. 숫자만 있는 열은 그대로 둬서 정렬이 된다.
    """
    for col in df.columns:
        if df[col].dtype == object:
            kinds = {type(v) for v in df[col] if v is not None}
            if len(kinds) > 1:
                df[col] = df[col].map(lambda v: "" if v is None else str(v))
    return df


def render_table(table: dict | None):
    if not table or not table.get("rows"):
        return
    try:
        df = pd.DataFrame(table["rows"], columns=unique_columns(table["columns"]))
        df = fix_mixed_columns(df)
    except Exception as e:  # 예상 못 한 표 형식이어도 대화 전체가 멈추지 않게
        st.warning(f"결과 표를 그리지 못했습니다: {e}")
        return
    # 금액·건수 같은 숫자 열은 천 단위 쉼표 (오른쪽 정렬은 기본). "YYYYMM" 같은 글자 열은 그대로
    number_cols = {
        c: st.column_config.NumberColumn(format="localized")
        for c in df.columns
        if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
    }
    st.dataframe(df, hide_index=True, width="stretch", column_config=number_cols)


def render_timeline(table: dict):
    """달 순서로 점을 찍는다. 한 줄에 4개씩, 열 이름은 위에 한 번만."""
    events = timeline_events(table)
    st.caption(timeline_legend(table))
    per_row = min(4, max(1, len(events)))
    for start in range(0, len(events), per_row):
        for col, ev in zip(st.columns(per_row), events[start:start + per_row]):
            with col:
                st.markdown(f"**● {ev['month']}**")
                st.write(ev["text"])


def render_links(table: dict):
    """연루자(가명 ID)마다 카드 하나. 가명 ID와 역할만 보여준다."""
    for card in link_rows(table):
        with st.container(border=True):
            st.markdown(f"**{card['title']}**")
            st.caption("  ·  ".join(f"{k}: {v}" for k, v in card["items"]))


def render_results(resp: dict):
    """결과 탭: 표는 항상, 타임라인·연결 표는 결과가 맞을 때만 (views.py 기준)."""
    views = result_views(resp)
    if not views:
        return
    if len(views) == 1:
        render_table(resp["table"])
        return
    for tab, name in zip(st.tabs(views), views):
        with tab:
            if name == "표":
                render_table(resp["table"])
            elif name == "타임라인":
                render_timeline(resp["table"])
            else:
                render_links(resp["table"])


def render_assistant(idx: int, resp: dict, is_last: bool):
    status = resp["status"]
    st.markdown(status_badge(status))

    reason = reason_label(resp.get("reason_code"))
    if status == "BLOCK":
        st.error(escape_markdown_tilde(resp["message"] or "허용되지 않는 요청입니다."))
        if reason:
            st.caption(f"사유: {reason}")
        return  # 차단이면 결과를 절대 보여주지 않는다
    if status == "ERROR":
        st.error(escape_markdown_tilde(resp["message"]))
        return
    if resp["message"]:
        (st.warning if status == "CLARIFY" else st.info)(escape_markdown_tilde(resp["message"]))
    if reason:
        st.caption(f"사유: {reason}")
    if resp["answer"]:
        st.write(escape_markdown_tilde(resp["answer"]))
    render_results(resp)

    if status == "CLARIFY" and is_last:
        options = resp["clarify_options"]
        if len(options) <= 2 and all(len(opt) <= 18 for opt in options):
            cols = st.columns(len(options) or 1)
            for j, (col, opt) in enumerate(zip(cols, options)):
                if col.button(opt, key=f"opt_{idx}_{j}", width="stretch"):
                    st.session_state.pending = opt
        else:
            for j, opt in enumerate(options):
                if st.button(opt, key=f"opt_{idx}_{j}", width="stretch"):
                    st.session_state.pending = opt

    if resp["evidence"]["applied_rules"] and st.session_state.selected != idx:
        if st.button("근거 보기", key=f"ev_{idx}"):
            st.session_state.selected = idx
            st.rerun()


def render_evidence(resp: dict):
    ev = resp["evidence"]
    st.markdown(status_badge(resp["status"]))
    render_pipeline(resp)
    render_query_basis(resp)

    rules = engine_rules(resp)  # 해석 규칙에서 보여준 시맨틱 규칙 id는 중복 표시하지 않음
    if rules:
        st.markdown("**적용한 기준**")
        for rule in rules:
            st.markdown(f"- {escape_markdown_tilde(rule)}")
    if ev["scope"]:
        st.markdown("**조회 범위**")
        for k, v in ev["scope"].items():
            st.markdown(f"- {k}: {escape_markdown_tilde(str(v))}")
    if ev["row_count"] is not None:
        st.metric("반환 행 수", ev["row_count"])
    if ev.get("truncated"):
        st.caption("행 수 상한에 도달해 결과의 앞부분만 표시했습니다.")
    if ev["empty_reason"]:
        st.warning(EMPTY_REASON.get(ev["empty_reason"], ev["empty_reason"]))
    if ev["validation"]:
        st.markdown("**검증 결과**")
        for v in ev["validation"]:
            icon = {"통과": "✅", "해당 없음": "➖", "꺼짐": "➖", "잘림: 앞부분만 표시": "ℹ️"}.get(v["result"], "⚠️")
            st.markdown(f"{icon} {v['check']} — {v['result']}")
    if resp.get("reason_code"):
        st.caption(f"사유: {reason_label(resp['reason_code'])}")
    if resp.get("request_id"):
        st.caption(f"요청 ID: `{resp['request_id']}`")
    if ev["sql"]:
        with st.expander("실행한 SQL"):
            st.code(ev["sql"], language="sql")
    if ev["query_ir"]:
        with st.expander("Query IR"):
            st.code(json.dumps(ev["query_ir"], ensure_ascii=False, indent=2), language="json")


# ---------------- 본문 ----------------
top_bar = st.container()  # 요청 건 바: 질문 처리 후 채움
chat_col, ev_col = st.columns([3, 2], gap="large")

example_target = st.session_state.target.strip() if target_ok else DEMO_TARGET
question = st.chat_input(f"질문을 입력하세요 (예: {example_target} 최근 사고 몇 건이야?)", disabled=not target_ok,
                         max_chars=QUESTION_MAX_LEN)
if st.session_state.pending:
    question, st.session_state.pending = st.session_state.pending, None
if question:
    send(question)

with top_bar:
    render_request_bar(st.session_state.target, st.session_state.messages,
                       len(st.session_state.get("report_items", [])), is_mock=not API_URL)


with chat_col:
    box = st.container(height=620)  # 대화는 이 안에서 스크롤, 근거 패널은 그대로 보이게
    msgs = st.session_state.messages
    if not msgs:
        box.write("왼쪽에서 예시 질문을 누르거나 아래 입력창에 질문하세요.")
    for i, m in enumerate(msgs):
        with box.chat_message(m["role"]):
            if m["role"] == "user":
                st.write(escape_markdown_tilde(m["text"]))
            else:
                is_last = i == len(msgs) - 1
                render_assistant(i, m["resp"], is_last=is_last)
                asked = asked_until(i)
                render_add_to_report(asked, m["resp"], st.session_state.target, key=str(i))
                if is_last:
                    render_next_questions(asked, m["resp"], st.session_state.target,
                                          on_pick=pick_question, key=str(i), disabled=not target_ok)

with ev_col:
    n_report = len(st.session_state.get("report_items", []))
    tab_ev, tab_report, tab_log = st.tabs(["근거", f"회신 보고서 ({n_report})", "조회 이력"])
    with tab_ev:
        with st.container(height=620):
            sel = st.session_state.selected
            if sel is None:
                st.caption("답변을 받으면 여기에 처리 과정, 해석 결과, 적용 기준, 조회 범위, 검증 결과가 표시됩니다.")
            else:
                render_evidence(st.session_state.messages[sel]["resp"])
    with tab_report:
        render_report_panel(st.session_state.target, st.session_state.session_id)
    with tab_log:
        render_history(st.session_state.messages, on_select=select_answer)

# 버튼(예시 질문, 재질문 선택지)으로 들어온 질문은 다음 실행에서 처리
if st.session_state.pending:
    st.rerun()