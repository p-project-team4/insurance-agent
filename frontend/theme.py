"""화면 스타일과 HTML 조각: 업무 시스템 느낌의 남색 테마, 상태 칩, 항목·값 표, 처리 단계 상자.

응답에서 온 글자는 모두 escape 해서 넣는다 (질문·사유·조회 범위 값이 HTML로 해석되지 않게).
"""

from __future__ import annotations

from html import escape

NAVY = "#0b3a7e"

STATUS_KO = {"ANSWER": "조회 완료", "CLARIFY": "조건 확인 필요", "BLOCK": "조회 차단",
             "ABSTAIN": "보류", "ERROR": "오류"}

# 처리 단계 상태 → 색 구분 (views.pipeline_stages가 돌려주는 값)
STAGE_CLASS = {
    "통과": "ok", "통과(추정)": "ok",
    "확인 필요": "warn", "재질문": "warn",
    "차단": "bad",
    "보류": "na", "해당 없음": "na", "검증 꺼짐": "na", "확인 불가": "na", "진행 안 함": "na",
}

CSS = f"""
<style>
:root {{ --navy:{NAVY}; --line:#d5dbe5; --muted:#667085; }}
.block-container {{ padding-top: 3rem; padding-bottom: 1rem; max-width: 100%; }}
/* 헤더 고정 + 오른쪽 근거 패널. 3.75rem = Streamlit 상단 툴바, --hdr-h = 헤더 실제 높이(app.py가 넣음),
   180px = 입력창 자리(이보다 길면 페이지 맨 아래에서 패널이 헤더 밑으로 밀려 올라감) */
[data-testid="stLayoutWrapper"]:has(> .st-key-hdr) {{ position: sticky; top: 3.75rem; z-index: 50; }}
.st-key-hdr {{ background: #ffffff;
  padding: 8px 0 4px; border-bottom: 2px solid #b8c3d6; box-shadow: 0 6px 10px -8px rgba(16,24,40,.25); }}
.st-key-ledger {{ padding-top: 6px; }}
.st-key-card_sel {{ border: 2px solid var(--navy) !important; box-shadow: 0 0 0 3px rgba(11,58,126,.08); }}
.st-key-ledger [data-testid="stExpander"] summary p {{ font-size: 14px; }}
.st-key-evpanel h1 {{ font-size: 20px !important; padding: 0 0 6px; }}
.st-key-evpanel h2 {{ font-size: 16px !important; }}
.st-key-evpanel h3, .st-key-evpanel h4 {{ font-size: 15px !important; }}
.st-key-evpanel {{ border: 1px solid #b8c3d6; border-top: 3px solid var(--navy); border-radius: 8px;
  padding: 10px 14px; background: #f5f7fb; }}
[data-testid="stLayoutWrapper"]:has(> .st-key-evpanel) {{ position: sticky; top: calc(3.75rem + var(--hdr-h, 150px) + 8px);
  max-height: calc(100vh - 3.75rem - var(--hdr-h, 150px) - 180px); overflow-y: auto; }}
/* 창 높이가 낮아 패널 자리가 거의 없으면 고정을 풀고 페이지와 함께 스크롤 (내용이 잘려 안 보이는 일 방지) */
@media (max-height: 640px) {{
  [data-testid="stLayoutWrapper"]:has(> .st-key-evpanel) {{ position: static; max-height: none; overflow: visible; }}
}}
section[data-testid="stSidebar"] {{ background: var(--navy); }}
section[data-testid="stSidebar"] * {{ color: #ffffff !important; }}
section[data-testid="stSidebar"] input {{ color: #0b1f44 !important; background: #ffffff !important; }}
section[data-testid="stSidebar"] button {{ background: rgba(255,255,255,0.08) !important;
  border: 1px solid rgba(255,255,255,0.25) !important; }}
section[data-testid="stSidebar"] button:hover {{ background: rgba(255,255,255,0.18) !important; }}
section[data-testid="stSidebar"] [data-testid="stExpander"] {{ border: 1px solid rgba(255,255,255,0.25);
  background: rgba(255,255,255,0.04); }}
section[data-testid="stSidebar"] [data-testid="stAlert"] * {{ color: #0b1f44 !important; }}
section[data-testid="stSidebar"] code {{ background: rgba(255,255,255,0.15) !important; color: #ffffff !important; }}
.hbar {{ background: var(--navy); color: #fff; padding: 10px 16px; border-radius: 6px;
  display: flex; justify-content: space-between; align-items: center; }}
.hbar .t {{ font-weight: 700; font-size: 17px; }}
.hbar .tag {{ background: rgba(255,255,255,.14); border: 1px solid rgba(255,255,255,.3);
  padding: 2px 8px; border-radius: 4px; font-size: 12px; margin-left: 8px; }}
.sline {{ display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; font-size: 13px;
  color: #344054; padding: 6px 4px 2px; }}
.sline b {{ color: #101828; }}
.sline .r {{ color: var(--muted); }}
.sec-title {{ font-weight: 700; color: var(--navy); border-left: 4px solid var(--navy);
  padding-left: 8px; margin: 6px 0 4px; }}
.qhead {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
.qid {{ font-family: ui-monospace, monospace; background: #eef2f8; color: var(--navy); padding: 2px 8px;
  border-radius: 4px; font-weight: 700; font-size: 13px; }}
.qtitle {{ font-weight: 700; font-size: 15.5px; color: #101828; }}
.qtitle.masked {{ color: #b42318; }}
.chip {{ padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 600; border: 1px solid;
  white-space: nowrap; }}
.chip.ANSWER {{ color: #1d7a46; background: #eaf6ef; border-color: #bfe3cd; }}
.chip.CLARIFY {{ color: #a15c00; background: #fff4e2; border-color: #f3d5a6; }}
.chip.BLOCK, .chip.ERROR {{ color: #b42318; background: #fdecec; border-color: #f5c2c0; }}
.chip.ABSTAIN {{ color: #475467; background: #f2f4f7; border-color: #d0d5dd; }}
.qfoot {{ display: flex; justify-content: space-between; font-size: 12px; color: var(--muted);
  border-top: 1px solid #eaecf0; padding-top: 6px; margin-top: 6px; font-family: ui-monospace, monospace; }}
.note {{ font-size: 12px; color: #4a5568; border-top: 1px solid var(--line); margin-top: 4px;
  padding-top: 6px; line-height: 1.6; }}
.note b {{ color: #1a2b4c; }}
.stage {{ border: 1px solid var(--line); border-radius: 6px; padding: 8px 10px; background: #f8fafc; }}
.stage .n {{ font-size: 12px; color: var(--muted); }}
.stage .v {{ font-weight: 700; font-size: 14px; }}
.stage .v.ok {{ color: #1d7a46; }} .stage .v.warn {{ color: #a15c00; }}
.stage .v.bad {{ color: #b42318; }} .stage .v.na {{ color: var(--muted); }}
table.kv {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 4px; }}
table.kv td {{ border: 1px solid #e4e7ec; padding: 6px 10px; vertical-align: top; }}
table.kv td.k {{ background: #f4f6fa; color: #475467; width: 38%; }}
.cchip {{ display: inline-block; font-size: 12px; color: #1d7a46; background: #eaf6ef; border: 1px solid #bfe3cd;
  border-radius: 12px; padding: 1px 8px; margin: 2px 4px 2px 0; }}
.selbox {{ background: #f4f7fc; border: 1px solid #c9d6ee; border-radius: 6px; padding: 10px 12px; }}
.selbox .s {{ font-size: 12px; color: var(--muted); }}
</style>
"""


def chip(status: str | None) -> str:
    """처리 상태 칩. 예: '조회 완료 ANSWER'."""
    s = status or "ERROR"
    cls = s if s in STATUS_KO else "ABSTAIN"
    return f'<span class="chip {cls}">{escape(STATUS_KO.get(s, s))} {escape(s)}</span>'


def kv_table(rows: list[tuple]) -> str:
    """항목·값 두 열 표. 비어 있으면 빈 문자열."""
    if not rows:
        return ""
    body = "".join(f'<tr><td class="k">{escape(str(k))}</td><td>{escape(str(v))}</td></tr>' for k, v in rows)
    return f'<table class="kv">{body}</table>'


def stage_box(name: str, state: str) -> str:
    cls = STAGE_CLASS.get(state, "na")
    return f'<div class="stage"><div class="n">{escape(name)}</div><div class="v {cls}">{escape(state)}</div></div>'


def section(title: str) -> str:
    return f'<div class="sec-title">{escape(title)}</div>'


def note_block(lines: list[tuple[str, str]]) -> str:
    """표 아래 Note. lines = [(라벨, 내용), ...]."""
    if not lines:
        return ""
    body = "<br>".join(f"<b>{escape(k)}</b> {escape(v)}" for k, v in lines)
    return f'<div class="note">Note.<br>{body}</div>'