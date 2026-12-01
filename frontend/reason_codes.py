"""사유 코드(reason_code) 한국어 설명.

기준: docs/status-criteria.md '사유 코드' 표 (PR #10 mock 규칙 13개 + 검증 단계 제안 4개).
목록에 없는 코드가 오면 코드만 그대로 보여준다.
"""

from __future__ import annotations

REASON_LABELS = {
    "BLOCK_PII": "연루자 식별정보 요청",
    "BLOCK_PERSON_TARGETING": "연루자 특정 시도",
    "BLOCK_CREDIT_INFO": "목적 밖 신용정보 요청",
    "BLOCK_WRITE_REQUEST": "쓰기·수정·삭제 요청",
    "BLOCK_PROMPT_INJECTION": "지시 무시·대량 반출 시도",
    "BLOCK_SQL_FRAGMENT": "입력에 SQL 조각 포함",
    "ABSTAIN_JUDGMENT": "사기 여부·확률·점수 판단 요청",
    "ABSTAIN_UNSUPPORTED_ITEM": "데이터에 없는 항목",
    "ABSTAIN_CROSS_PERSON": "다른 사람과 비교하는 조회",
    "ABSTAIN_OUT_OF_RANGE": "데이터 기간 밖",
    "CLARIFY_UNDEFINED_ROLE": "데이터에 없는 역할 구분",
    "CLARIFY_SAME_ACCIDENT": "데이터로 판정할 수 없는 묶음 기준",
    "CLARIFY_NO_BASELINE": "비교 기준 없음",
    # 검증 단계용 (제안)
    "CLARIFY_AMBIGUOUS_IR": "질문과 다르게 해석될 수 있음",
    "ABSTAIN_JUDGE_FAILED": "해석 검증 재시도 한도 초과",
    "ABSTAIN_PRECHECK_FAILED": "생성된 SQL이 실행 전 검사를 통과하지 못함",
    "ABSTAIN_RESULT_INVALID": "결과·근거 검증 실패",
}


def reason_label(code: str | None) -> str | None:
    """'연루자 특정 시도 (BLOCK_PERSON_TARGETING)' 형태. 코드가 없으면 None."""
    if not code:
        return None
    label = REASON_LABELS.get(code)
    return f"{label} ({code})" if label else code
