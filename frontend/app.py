"""보험 조사 지원 시스템 UI (Streamlit).

실행: streamlit run app.py
백엔드 연결: API_URL=http://localhost:8000/query streamlit run app.py
"""

import json
from datetime import datetime
from html import escape

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from client import API_URL, QUESTION_MAX_LEN, ask, new_session_id
from mock_data import example_questions, is_valid_target
from reason_codes import reason_label
from semantic import engine_rules
from theme import CSS, chip, kv_table, note_block, section
from ui_extras import (
    clear_report,
    init_report_state,
    render_add_to_report,
    render_next_questions,
    render_report_panel,
)
from views import (
    card_question,
    chart_spec,
    fmt_value,
    link_rows,
    result_views,
    table_notes,
    timeline_events,
    timeline_legend,
)
from workbench import STATUS_KO, render_header, render_history, render_pipeline, render_query_basis

st.set_page_config(page_title="보험 조사 지원", page_icon="🔎", layout="wide")
st.markdown(CSS, unsafe_allow_html=True)  # 업무 시스템 스타일 (theme.py)

# 시연용 요청 대상자 (모의DB에 있는 숫자 가명 차주번호 join_sn). README "시연용 요청 대상자" 참고.
DEMO_TARGET = "9000101"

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
    st.session_state.pop("_request_no_input", None)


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
                df[col] = df[col].map(lambda v: None if v is None else str(v))  # 빈 값은 표에서 "-"로
    return df


def _right_text_column():
    """빈 값이 있는 숫자 열용. 오른쪽 정렬은 Streamlit 1.5x 후반부터 지원해서, 없으면 기본 정렬로."""
    try:
        return st.column_config.TextColumn(alignment="right")
    except TypeError:
        return st.column_config.TextColumn()


def table_frame(table: dict) -> tuple[pd.DataFrame, dict]:
    """표시용 DataFrame과 열 설정.

    - 빈 값(NULL)이 없는 숫자 열: 숫자 그대로 두고 천 단위 쉼표 (숫자 정렬 유지)
    - 빈 값이 있는 열: fmt_value로 글자로 바꿔 빈 칸을 "-"로 (Streamlit은 숫자 열의 빈 값을 "None"으로 그려서)
    """
    df = pd.DataFrame(table["rows"], columns=unique_columns(table["columns"]))
    df = fix_mixed_columns(df)
    config = {}
    for c in df.columns:
        numeric = pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
        if df[c].isna().any():
            df[c] = df[c].map(fmt_value)
            if numeric:
                config[c] = _right_text_column()
        elif numeric:
            config[c] = st.column_config.NumberColumn(format="localized")
    return df, config


def render_chart(df: pd.DataFrame, spec: dict):
    """표 옆 작은 차트. 빈 값은 점을 찍지 않고 비워 둔다 (0으로 채우지 않음)."""
    x, y = df.columns[spec["x"]], df.columns[spec["y"]]
    data = pd.DataFrame({"x": df[x].astype(str), "y": pd.to_numeric(df[y], errors="coerce")})
    if spec["kind"] == "line":
        chart = alt.Chart(data).mark_line(point=alt.OverlayMarkDef(color="#0b3a7e"), color="#0b3a7e").encode(
            x=alt.X("x:N", title=None, sort=None), y=alt.Y("y:Q", title=None))
    else:
        chart = alt.Chart(data).mark_bar(color="#0b3a7e").encode(
            y=alt.Y("x:N", title=None, sort=None), x=alt.X("y:Q", title=None))
    st.markdown(section(f"{y} {'월별 추이' if spec['kind'] == 'line' else '분포'}"), unsafe_allow_html=True)
    chart = chart.properties(height=180)
    try:  # Streamlit 1.51+ : width, 1.50 : use_container_width (requirements는 1.50 이상)
        st.altair_chart(chart, width="stretch")
    except TypeError:
        st.altair_chart(chart, use_container_width=True)


def render_table(table: dict | None, resp: dict | None = None):
    """조회 결과 표 + (맞을 때만) 옆에 작은 차트 + 표 아래 Note."""
    if not table or not table.get("rows"):
        return
    try:
        df, config = table_frame(table)
        raw = fix_mixed_columns(pd.DataFrame(table["rows"], columns=unique_columns(table["columns"])))
    except Exception as e:  # 예상 못 한 표 형식이어도 대화 전체가 멈추지 않게
        st.warning(f"결과 표를 그리지 못했습니다: {e}")
        return
    spec = chart_spec(table)
    left, right = st.columns([3, 2], gap="medium") if spec else (st.container(), None)
    with left:
        st.markdown(section("조회 결과"), unsafe_allow_html=True)
        st.dataframe(df, hide_index=True, width="stretch", column_config=config)
    if right is not None:
        with right:
            render_chart(raw, spec)
    if resp is not None:
        st.markdown(note_block(table_notes(resp, engine_rules(resp))), unsafe_allow_html=True)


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
        render_table(resp["table"], resp)
        return
    for tab, name in zip(st.tabs(views), views):
        with tab:
            if name == "표":
                render_table(resp["table"], resp)
            elif name == "타임라인":
                render_timeline(resp["table"])
            else:
                render_links(resp["table"])


def render_assistant(idx: int, resp: dict, is_last: bool):
    status = resp["status"]

    reason = reason_label(resp.get("reason_code"))
    if status == "BLOCK":
        st.error(resp["message"] or "허용되지 않는 요청입니다.")
        if reason:
            st.caption(f"사유: {reason}")
        return  # 차단이면 결과를 절대 보여주지 않는다
    if status == "ERROR":
        st.error(resp["message"])
        return
    if resp["message"]:
        (st.warning if status == "CLARIFY" else st.info)(resp["message"])
    if reason:
        st.caption(f"사유: {reason}")
    if resp["answer"]:
        st.write(resp["answer"])
    render_results(resp)

    if status == "CLARIFY" and is_last:
        cols = st.columns(len(resp["clarify_options"]) or 1)
        for j, (col, opt) in enumerate(zip(cols, resp["clarify_options"])):
            if col.button(opt, key=f"opt_{idx}_{j}"):
                st.session_state.pending = opt


VALIDATION_MARK = {"통과": "✓", "해당 없음": "–", "꺼짐": "–", "잘림: 앞부분만 표시": "ℹ"}


def render_evidence(resp: dict, qno: str, question: str):
    """근거 검증 패널: 선택된 질의 → 처리 파이프라인 → 해석 조건·규칙 → 조회 범위·검증 → SQL·Query IR."""
    ev = resp["evidence"]
    st.markdown(f'<div class="selbox"><div class="s">선택된 질의 <b>{escape(qno)}</b></div>'
                f'<div class="qtitle" style="margin:4px 0 6px">{escape(question)}</div>{chip(resp["status"])}</div>',
                unsafe_allow_html=True)
    render_pipeline(resp)
    render_query_basis(resp)

    rows = list((ev["scope"] or {}).items())
    if ev["row_count"] is not None:
        rows.append(("반환 행 수", f"{ev['row_count']:,}행" + (" (앞부분만 반환)" if ev.get("truncated") else "")))
    for v in ev["validation"] or []:
        rows.append((v["check"], f"{VALIDATION_MARK.get(v['result'], '⚠')} {v['result']}"))
    if resp.get("reason_code"):
        rows.append(("사유", reason_label(resp["reason_code"])))
    if resp.get("request_id"):
        rows.append(("요청 ID", resp["request_id"]))
    if rows:
        st.markdown(section("조회 범위 및 검증") + kv_table(rows), unsafe_allow_html=True)
    if ev.get("truncated"):
        st.caption("행 수 상한에 도달해 결과의 앞부분만 표시했습니다.")
    if ev["empty_reason"]:
        st.warning(EMPTY_REASON.get(ev["empty_reason"], ev["empty_reason"]))
    rules = engine_rules(resp)  # 해석 규칙에서 보여준 시맨틱 규칙 id는 중복 표시하지 않음
    if rules:
        st.markdown(section("적용한 기준"), unsafe_allow_html=True)
        st.markdown("\n".join(f"- {rule}" for rule in rules))
    if ev["sql"] or ev["query_ir"]:
        tab_sql, tab_ir = st.tabs(["SQL", "Query IR"])
        with tab_sql:
            st.code(ev["sql"] or "-", language="sql")
        with tab_ir:
            st.code(json.dumps(ev["query_ir"], ensure_ascii=False, indent=2) if ev["query_ir"] else "-",
                    language="json")


# ---------------- 본문 ----------------


def qa_pairs() -> list[tuple[int, str | None, dict]]:
    """[(응답 메시지 번호, 질문, 응답 메시지), ...] 질의 카드 하나가 한 쌍."""
    out, q = [], None
    for i, m in enumerate(st.session_state.messages):
        if m["role"] == "user":
            q = m["text"]
        else:
            out.append((i, q, m))
    return out


example_target = st.session_state.target.strip() if target_ok else DEMO_TARGET
question = st.chat_input(f"질문을 입력하세요 (예: {example_target} 최근 사고 몇 건이야?)", disabled=not target_ok,
                         max_chars=QUESTION_MAX_LEN)
if st.session_state.pending:
    question, st.session_state.pending = st.session_state.pending, None
if question:
    send(question)

n_report = len(st.session_state.get("report_items", []))
# 화면 구성 (Claude 앱처럼): 고정 헤더 / 가운데 질의 카드 / 오른쪽 근거 패널(열면 가운데를 밀어냄, 닫으면 전체 폭)
PANEL_TABS = ["근거 검증", "회신 초안", "조회 이력"]
st.session_state.setdefault("drawer_open", False)
st.session_state.setdefault("panel_tab", PANEL_TABS[0])


def open_panel(tab: str | None = None):
    st.session_state.drawer_open = True
    if tab:
        st.session_state.panel_tab = tab


def close_panel():
    st.session_state.drawer_open = False


# 보고서에 담으면 짧게 알림 (담은 개수가 늘었을 때만)
if n_report > st.session_state.get("_report_seen", 0):
    st.toast(f"회신 초안에 담았습니다 ({n_report}건)")
st.session_state._report_seen = n_report

with st.container(key="hdr"):
    render_header(st.session_state.target, st.session_state.session_id, st.session_state.messages, n_report,
                  is_mock=not API_URL)
    t1, t2, t3 = st.columns([8, 2, 2], vertical_alignment="center")
    t1.markdown(section("질의 및 조회 원장"), unsafe_allow_html=True)
    t2.button(f"회신 초안 ({n_report})", on_click=open_panel, args=("회신 초안",), width="stretch", key="hdr_report")
    if st.session_state.drawer_open:
        t3.button("근거 패널 닫기 ✕", on_click=close_panel, width="stretch", key="drawer_btn")
    else:
        t3.button("◂ 근거 패널 열기", on_click=open_panel, width="stretch", key="drawer_btn")
pairs = qa_pairs()
if st.session_state.drawer_open:
    chat_col, ev_col = st.columns([3, 2], gap="large")
else:
    chat_col, ev_col = st.container(), None


def render_card(n: int, i: int, q: str | None, m: dict, is_last: bool) -> None:
    resp = m["resp"]
    head, btns = st.columns([11, 9], vertical_alignment="center")
    title = card_question(q, resp["status"])
    masked = " masked" if resp["status"] == "BLOCK" else ""
    head.markdown(f'<div class="qhead"><span class="qid">Q-{n:02d}</span>{chip(resp["status"])}'
                  f'<span class="qtitle{masked}">{escape(title)}</span></div>', unsafe_allow_html=True)
    with btns:
        b1, b2 = st.columns(2)
        if st.session_state.selected == i and st.session_state.drawer_open:
            b1.button("근거 검수중", key=f"ev_{i}", type="primary", width="stretch")
        elif b1.button("근거 보기", key=f"ev_{i}", width="stretch"):
            st.session_state.selected = i
            open_panel("근거 검증")
            st.rerun()
        with b2:
            render_add_to_report(asked_until(i), resp, st.session_state.target, key=str(i))
    render_assistant(i, resp, is_last=is_last)
    if is_last:
        render_next_questions(asked_until(i), resp, st.session_state.target,
                              on_pick=pick_question, key=str(i), disabled=not target_ok)
    st.markdown(f'<div class="qfoot"><span>시각 {escape(m.get("at", ""))}</span>'
                f'<span>요청 ID {escape(resp.get("request_id") or "-")}</span></div>', unsafe_allow_html=True)


with chat_col:
    box = st.container(key="ledger")
    if not pairs:
        box.info("**시작하기** · 왼쪽 '자주 쓰는 조회'에서 S1~S6 질문을 누르거나, 아래 입력창에 질문하세요 "
                 f"(예: {example_target} 최근 사고 몇 건이야?). 카드의 '근거 보기'를 누르면 오른쪽에 해석·검증 근거가 열립니다.")
    for n, (i, q, m) in enumerate(pairs, start=1):
        is_last = n == len(pairs)
        is_sel = st.session_state.drawer_open and st.session_state.selected == i
        if is_last or is_sel:  # 최신 카드와 근거를 보고 있는 카드만 펼친다
            with box.container(border=True, key="card_sel" if is_sel else f"card_{i}"):
                render_card(n, i, q, m, is_last)
        else:  # 지난 카드는 한 줄로 접어 둔다
            st_ko = STATUS_KO.get(m["resp"]["status"], m["resp"]["status"])
            with box.expander(f"Q-{n:02d} · {st_ko} · {card_question(q, m['resp']['status'])}"):
                render_card(n, i, q, m, is_last)

# 새 답변이 생긴 실행에서만 페이지를 맨 아래(최신 카드)로 내린다. Streamlit은 이미 맨 아래에 있을 때만
# 따라 내려가므로, 지난 카드를 보려고 위로 올린 상태에서 질문하면 새 카드가 화면 밖에 남는다.
# 근거 보기 같은 다른 버튼에서는 위치를 그대로 둔다. 응답 수를 넣어 매번 다른 내용으로 보내야 스크립트가 다시 돈다.
_SCROLL_TO_LATEST = """<script>
const doc = window.parent.document;
const page = doc.querySelector('[data-testid="stAppScrollToBottomContainer"]') || doc.querySelector('[data-testid="stMain"]');
const down = () => { if (page) page.scrollTop = page.scrollHeight; };
down(); setTimeout(down, 400);  // 표·차트가 늦게 그려져 높이가 늘어나는 경우까지
</script>"""
if len(pairs) > st.session_state.get("_ledger_seen", 0):
    with chat_col:
        components.html(f"<!-- {len(pairs)} -->{_SCROLL_TO_LATEST}", height=0)
st.session_state._ledger_seen = len(pairs)

if ev_col is not None:
  with ev_col, st.container(border=False, key="evpanel"):  # 근거 패널: 헤더 아래 고정, 안에서 따로 스크롤
    # 닫기는 헤더의 "근거 패널 닫기" 버튼으로 (헤더가 고정이라 늘 보임). 탭은 좁은 화면에서도 잘리지 않게 한 줄 전체를 쓴다
    st.segmented_control("패널", PANEL_TABS, key="panel_tab", label_visibility="collapsed", width="stretch")
    tab = st.session_state.panel_tab or PANEL_TABS[0]
    if tab == "근거 검증":
        sel = st.session_state.selected
        if sel is None:
            st.caption("질의 카드에서 '근거 보기'를 누르면 처리 과정, 해석 조건, 조회 범위, 검증 결과가 표시됩니다.")
        else:
            no, text = next(((f"Q-{n:02d}", card_question(q, m["resp"]["status"]))
                             for n, (i, q, m) in enumerate(pairs, 1) if i == sel), ("", ""))
            render_evidence(st.session_state.messages[sel]["resp"], no, text)
    elif tab == "회신 초안":
        render_report_panel(st.session_state.target, st.session_state.session_id)
    else:
        render_history(st.session_state.messages, on_select=select_answer)

# 버튼(예시 질문, 재질문 선택지)으로 들어온 질문은 다음 실행에서 처리
if st.session_state.pending:
    st.rerun()

# 헤더 높이는 화면 폭에 따라 한두 줄로 바뀐다. 실제 높이를 CSS 변수(--hdr-h)로 넘겨,
# 근거 패널이 헤더 바로 아래에 붙고 헤더에 가려지지 않게 한다 (theme.py에서 사용)
components.html("""<script>
const doc = window.parent.document;
const set = () => { const h = doc.querySelector('.st-key-hdr');
  if (h) doc.documentElement.style.setProperty('--hdr-h', h.offsetHeight + 'px'); };
set(); setInterval(set, 300);  // 헤더가 다시 그려지거나 줄바꿈될 때도 따라가도록 주기적으로 맞춤
</script>""", height=0)