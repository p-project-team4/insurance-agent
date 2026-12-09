"""조회 근거: 시맨틱 레이어가 보고한 해석 근거(evidence.semantic)와 Query IR을 사람이 읽는 말로 바꾼다.

evidence.semantic (백엔드 contracts.SemanticEvidence):
- semantic_rules:   해석할 때 참고한 업무 규칙 id (준수 여부를 검증한 것은 아님)
- default_rules:    적용된 기본 해석 규칙 id
- constraint_rules: 통과한 제약 조건 검사 id
- time_basis:       기간 해석 기준 ("explicit", "previous_ir", "data_reference_month=2020-06", "current_date=…")

이름의 기준은 semantic_layer/src/semantic_layer/insurance_catalog/*.yaml 이다.
카탈로그에 규칙·지표가 추가되면 아래 표에도 한 줄씩 추가한다. 표에 없는 id는 id 그대로 보여준다.
"""

from __future__ import annotations

REFERENCED = "해석 시 참고한 업무 규칙"
PASSED = "해석 제약 조건 통과"
REFERENCED_NOTE = "해석할 때 참고한 규칙이며, 준수 여부를 검증한 결과는 아닙니다."

# ---------- 카탈로그 이름 (insurance_catalog 기준) ----------

METRIC_NAMES = {
    "accident_count": "보험 사고 건수",
    "claim_count": "보험금 청구 건수",
    "investigated_claim_count": "지급조사 이력이 있는 청구 건수",
    "paid_amount_sum": "기록된 보험금 지급액 합계",
}
DIMENSION_NAMES = {
    "accident_month": "사고발생월",
    "payment_month": "지급월",
    "contract_start_month": "보험 시작월",
}
ROLE_NAMES = {"insured": "피보험자", "victim": "피해자"}

# 규칙 id → 화면 문장 (rules.yaml의 name·instruction을 조사 담당자가 읽기 쉬운 한 문장으로 옮김)
SEMANTIC_RULES = {
    "distinguish_accident_claim": "사고 건수와 보험금 청구 건수를 구분하여 집계합니다.",
    "distinguish_investigation_fraud": "지급조사 이력과 보험사기 확정을 구분합니다. 확정 건수는 지원하지 않습니다.",
    "payment_attribution_scope": "지급액은 대상자 관련 청구 전체에 기록된 금액으로 계산합니다.",
    "distinguish_payment_and_investigation_month": "조사 착수·완료 시점을 지급월로 대체하지 않습니다.",
    "distinguish_accident_and_claim_report_month": "청구 접수월을 사고발생월로 대체하지 않습니다.",
    "preserve_explicit_user_intent": "질문에 명시된 조건을 임의로 빼거나 바꾸지 않습니다.",
    "role_population": "피보험자·피해자 역할별 청구를 구분하고, 역할별 결과를 더하지 않습니다.",
}
DEFAULT_RULES = {
    "default_time_dimension": "기간 기준이 명시되지 않아 지표의 기본 시간 기준을 적용했습니다.",
    "relative_time_reference": "'최근' 기간은 데이터 기준월을, 올해·작년·이번 달은 오늘 날짜를 기준으로 계산했습니다.",
}
CONSTRAINT_RULES = {
    "subject_matches_target": "조사 대상 일치",
    "period_required": "조회 기간 해석 완료",
    "metric_dimension_compatibility": "지표와 기간·묶음 기준 호환",
    "metric_combination_compatibility": "지원하는 지표 조합",
    "supported_catalog_ids": "지원하는 지표 및 차원",
}


def _ym(value) -> str:
    """'2020-04' → '2020.04'. 그 밖은 그대로."""
    s = str(value or "")
    return s.replace("-", ".") if len(s) == 7 and s[4] == "-" else s


def escape_markdown_tilde(text: str | None) -> str:
    """Streamlit GFM 마크다운이 쌍으로 나온 '~'를 취소선(<del>)으로 오파싱하지 않도록 이스케이프한다."""
    if not text:
        return ""
    return str(text).replace("\\~", "~").replace("~", "\\~")


def _names(ids, table) -> str:
    return ", ".join(table.get(str(i), str(i)) for i in ids or [])


def time_basis_text(basis: str | None, period: dict | None = None) -> str | None:
    """기간 해석 기준을 문장으로. 알 수 없는 값은 그대로 보여준다."""
    if not basis:
        return None
    if basis == "explicit":
        return "질문에 기간이 명시되어 그대로 사용"
    if basis == "previous_ir":
        return "마지막 성공 조회의 기간을 이어받음"
    if basis.startswith("data_reference_month="):
        month = _ym(basis.split("=", 1)[1])
        return f"데이터 기준월({month})을 기준으로 계산"
    if basis.startswith("current_date="):
        return f"오늘 날짜({basis.split('=', 1)[1]})를 기준으로 계산"
    if basis.startswith("available_range="):
        raw = basis.split("=", 1)[1]
        if ".." in raw:
            start, end = raw.split("..", 1)
            return f"가용 데이터 전체 범위({_ym(start)} ~ {_ym(end)}) 적용"
        return f"가용 데이터 전체 범위({raw}) 적용"
    return basis


def semantic_evidence(resp: dict) -> dict:
    """정리된 evidence.semantic. 없으면 빈 값."""
    sem = (resp.get("evidence") or {}).get("semantic") or {}
    return {
        "semantic_rules": list(sem.get("semantic_rules") or []),
        "default_rules": list(sem.get("default_rules") or []),
        "constraint_rules": list(sem.get("constraint_rules") or []),
        "time_basis": sem.get("time_basis"),
    }


def ir_dimensions(ir) -> list[str]:
    """집계 차원: group_by와 dimensions를 합친 것 (순서 유지, 중복 제거). 시맨틱 레이어도 둘을 함께 집계 차원으로 본다."""
    if not isinstance(ir, dict):
        return []
    out = []
    for key in ("group_by", "dimensions"):
        vals = ir.get(key)
        if isinstance(vals, list):
            out += [str(v) for v in vals]
    return list(dict.fromkeys(out))


def query_conditions(resp: dict) -> list[tuple[str, str]]:
    """해석된 조회 조건: [("조사 대상", "A (피보험자)"), ("조회 지표", …), ("조회 기간", …), ("기간 기준", …), ("묶는 기준", …), ("기간 해석", …)].
    Query IR이 없으면 기간 해석만 (있을 때)."""
    ir = (resp.get("evidence") or {}).get("query_ir")
    sem = semantic_evidence(resp)
    out = []
    period = None
    if isinstance(ir, dict) and "subject" in ir:
        role = ROLE_NAMES.get(ir.get("role"))
        out.append(("조사 대상", f"{ir['subject']} ({role})" if role else str(ir["subject"])))
        if ir.get("metrics"):
            out.append(("조회 지표", _names(ir["metrics"], METRIC_NAMES)))
        period = ir.get("period") if isinstance(ir.get("period"), dict) else None
        if period and period.get("start"):
            out.append(("조회 기간", f"{_ym(period['start'])} ~ {_ym(period.get('end'))}"))
            if period.get("date_type"):
                out.append(("기간 기준", DIMENSION_NAMES.get(period["date_type"], period["date_type"])))
        else:
            out.append(("조회 기간", "지정 없음"))
        dims = ir_dimensions(ir)
        if dims:
            out.append(("묶는 기준", _names(dims, DIMENSION_NAMES)))
    basis = time_basis_text(sem["time_basis"], period)
    if basis:
        out.append(("기간 해석", basis))
    return out


def applied_rules(resp: dict) -> dict:
    """해석 규칙: {"해석 시 참고한 업무 규칙": [문장], "기본 적용 조건": [문장], "해석 제약 조건 통과": [이름]}. 빈 묶음은 뺀다."""
    sem = semantic_evidence(resp)
    groups = {
        REFERENCED: [SEMANTIC_RULES.get(r, r) for r in sem["semantic_rules"]],
        "기본 적용 조건": [DEFAULT_RULES.get(r, r) for r in sem["default_rules"]],
        PASSED: [CONSTRAINT_RULES.get(r, r) for r in sem["constraint_rules"]],
    }
    return {k: v for k, v in groups.items() if v}


def engine_rules(resp: dict) -> list[str]:
    """'적용한 기준'에 보여줄 문장. 백엔드 applied_rules에는 시맨틱 규칙 id가 섞여 오므로,
    위 해석 규칙에서 이미 보여준 id(와 카탈로그에 있는 규칙 id)는 뺀다."""
    sem = semantic_evidence(resp)
    shown = {*sem["semantic_rules"], *sem["default_rules"], *sem["constraint_rules"],
             *SEMANTIC_RULES, *DEFAULT_RULES, *CONSTRAINT_RULES}
    rules = (resp.get("evidence") or {}).get("applied_rules") or []
    return [r for r in rules if r not in shown]
