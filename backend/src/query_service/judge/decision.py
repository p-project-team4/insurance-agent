"""판정(JudgeVerdict)을 그래프가 쓸 결과(JudgeDecision)로 바꾼다.

| 판정            | action  | 그래프 처리 (graph/nodes.py의 judge 노드)                         |
|-----------------|---------|-------------------------------------------------------------------|
| PASS            | PASS    | engine으로 진행                                                   |
| RETRY           | RETRY   | failure(stage=judge, code=JUDGE_<오류 종류>)를 남기고 retry →      |
|                 |         | interpret 재해석. 한도를 넘으면 ABSTAIN_JUDGE_FAILED              |
| CLARIFY         | CLARIFY | CLARIFY_AMBIGUOUS_IR로 응답 (선택지 포함)                          |
| 판정 실패(None) | ABSTAIN | ABSTAIN_JUDGE_FAILED로 응답. 검사를 못 했으니 통과시키지 않는다    |

코드로 하는 검사 (#72). Judge(LLM)의 판정 뒤에 정해진 규칙 두 개를 적용한다. 프롬프트는 그대로다.

1. 근거 없는 나누는 기준 (GROUP_BY_WITHOUT_REQUEST): query_ir에 group_by가 있는데 질문(과 재질문에
   사용자가 답한 문장)에 나눠 달라는 표현이 없고 previous_ir에서 이어받은 것도 아니면 RETRY로
   만든다. Judge가 PASS를 냈어도 그렇다.
   근거: 오류 주입에서 "2019년 사고는 몇 건이야?"에 월별 group_by를 붙인 해석을 Judge가 8번
   모두 통과시켰고, 이유 문장 대부분이 group_by를 언급조차 하지 않았다 (2026-12-09).
   카탈로그에는 group_by를 기본으로 붙이는 규칙이 없다. 나눠 달라는 표현은 시맨틱 레이어가
   쓰는 것(semantic_layer.service._EDIT_HINTS["group_by"])에 몇 개를 더한 것이다. 표현 목록이
   넓을수록 이 검사는 덜 걸리므로, 넓히는 쪽이 맞는 해석을 막지 않는 쪽이다.

2. 대안이 없는 기간 기준 RETRY (SINGLE_TIME_BASIS): 아래가 모두 맞으면 RETRY를 PASS로 바꾸고
   어느 기준으로 셌는지 답의 근거(applied_rules)에 안내 문구를 붙인다.
   - Judge가 기간 기준만 문제 삼았다 (error_types가 TIME_BASIS_CONFUSION 하나).
   - IR의 지표가 모두 카탈로그에서 기간 기준을 하나만 허용하고, IR이 그 기준을 쓴다.
   - IR의 기간 값이 질문과 같다는 것을 코드로 확인했다: 질문에 적힌 기간(예: "2018년 9월")과
     IR의 시작·종료월이 같거나, 질문에 기간이 없고 previous_ir의 기간을 그대로 이어받았다.
     확인할 수 없는 표현(작년, 최근, 2018-10 등)이 있거나, 읽은 기간 말고도 숫자나 기간을
     가리키는 말이 문장에 남아 있으면 바꾸지 않는다.
   - 질문에 청구를 접수한 때를 가리키는 표현(접수, 청구한 등)이나 기준을 밝히는 표현이 없다.
   근거: Judge는 "N월 보험금 청구는 몇 건이야?"를 청구 접수월로 읽고 막는다 (10번 중 4~5번).
   청구 건수는 사고발생월만 기준으로 쓸 수 있어서 재해석해도 다른 IR이 나올 수 없다.
   기간 값 확인이 필요한 이유: Judge의 오류 종류에는 "기간 값이 틀림"이 없어서, 달이 틀린
   해석도 TIME_BASIS_CONFUSION으로 분류한다. 이 확인 없이 바꿨더니 오류 주입에서 틀린 답이
   0번에서 18번으로 늘었다 (브랜치 attempt/72-single-basis-override).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from insurance_common import QueryIR
from semantic_layer.catalog_models import LogicalCatalog, TimeDimension
from semantic_layer.service import INSURANCE_CATALOG, load_catalog

from query_service.contracts import ReasonCode
from query_service.judge.claude import Judge
from query_service.judge.models import JudgeRequest, JudgeVerdict

Action = Literal["PASS", "RETRY", "CLARIFY", "ABSTAIN"]

FAILED_MESSAGE = "질문 해석을 검증하지 못해 답을 확정할 수 없습니다."
# 판정 기록(감사 로그)에 남기는 값. Judge의 판정을 코드 규칙이 바꿨다는 표시
OVERRIDE_SINGLE_TIME_BASIS = "SINGLE_TIME_BASIS"
OVERRIDE_GROUP_BY = "GROUP_BY_WITHOUT_REQUEST"
GROUP_BY_MESSAGE = (
    "질문에 결과를 나눠 달라는 표현이 없는데 query_ir에 나누는 기준(group_by: {group_by})이 "
    "들어 있습니다. 질문이 요구하지 않았으면 group_by를 비워야 합니다."
)
# 사용자가 결과를 나눠 달라고 한 표현. 앞의 다섯은 시맨틱 레이어(_EDIT_HINTS["group_by"])와 같다.
GROUP_BY_REQUEST = re.compile(r"별|그룹|구분|단위|묶|나눠|나누|마다|추이|매월|매달|월간|비교")
# 청구를 접수한 때나 기간 기준을 사용자가 직접 밝힌 표현. 있으면 기준을 대신 정하지 않는다.
STATED_BASIS = re.compile(r"접수|청구한|청구된|청구일|신청|기준|사고월|지급월|계약월")
_RANGE = re.compile(r"(?<!\d)(\d{4})년\s*(\d{1,2})월\s*부터\s*(?:(\d{4})년\s*)?(\d{1,2})월\s*까지")
_YEAR_MONTH = re.compile(r"(?<!\d)(\d{4})년\s*(\d{1,2})월")
_YEAR = re.compile(r"(?<!\d)(\d{4})년")
# 읽은 기간 표현 하나를 뺀 나머지 문장에 이것이 있으면, 기간을 코드로 확인하지 못한 것이다.
# - 숫자: 읽지 못한 날짜 표기(2018-10, 2018.10, 18년, 15일)와 기간 길이(3개월, 2주)는 모두
#   숫자를 쓴다. 표기를 하나씩 나열하지 않고 숫자가 남아 있으면 확인하지 못한 것으로 본다.
# - 낱말: 기간을 가리키거나 좁히거나 빼는 표현. 시맨틱 레이어가 같은 목적으로 쓰는 목록
#   (semantic_layer.clarification의 _PERIOD_DETAIL, _QUALIFIER)에 낱말 몇 개를 더했다.
# 목록이 넓을수록 규칙이 판정을 덜 바꾸므로, 넓히는 쪽이 틀린 기간을 통과시키지 않는 쪽이다.
_UNREAD_TIME = re.compile(
    r"\d|[~∼]"
    r"|작년|올해|내년|전년|금년|당해|지난|최근|이번|저번|다음|어제|오늘|그제|내일"
    r"|전월|당월|금월|이달|분기|반기|반년|연초|연말|개월|(?:한|두|세|네|몇)\s*(?:달|해|주)"
    r"|하루|며칠|일주일|보름|부터|까지|동안|이후|이전|이래|전후"
    r"|마지막|처음|첫|초순|상순|중순|하순|(?<![가-힣])[초말](?![가-힣])"
    r"|아니|아닌|말고|제외|빼|뺀|대신"
)
NO_PERIOD = "none"  # 질문에 기간 표현이 없다


def stated_period(text: str) -> tuple[str, str] | str | None:
    """질문에 적힌 기간을 (시작월, 종료월)로 읽는다. 연도 하나, 연·월 하나, "…부터 …까지"만 읽는다.

    기간 표현이 없으면 NO_PERIOD, 읽을 수 없는 표현(작년, 분기, 2018-10, 연도가 둘 이상 등)이
    있으면 None이다. None이면 호출한 쪽이 아무것도 바꾸지 않는다.

    읽은 표현 하나를 뺀 나머지 문장에 숫자나 기간 낱말(_UNREAD_TIME)이 남아 있으면 None이다.
    "2018년 7월부터 12월까지 중 최근 3개월"처럼 읽은 범위를 좁히는 말이 뒤따르거나, "2018-10"
    처럼 읽지 못하는 표기만 있을 때 범위 전체나 "기간 없음"으로 잘못 읽지 않기 위해서다.
    """
    period: tuple[str, str] | str = NO_PERIOD
    rest = text
    for pattern in (_RANGE, _YEAR_MONTH, _YEAR):
        found = pattern.search(text)
        if not found:
            continue
        groups = found.groups()
        y1, m1 = groups[0], groups[1] if len(groups) > 1 else None
        y2, m2 = (groups[2] or y1, groups[3]) if len(groups) == 4 else (y1, m1)
        if any(m is not None and not 1 <= int(m) <= 12 for m in (m1, m2)):
            return None
        period = (f"{y1}-{int(m1 or 1):02d}", f"{y2}-{int(m2 or 12):02d}")
        rest = text[: found.start()] + " " + text[found.end() :]
        break
    if _UNREAD_TIME.search(rest):
        return None
    return period


def period_matches_question(
    texts: Sequence[str], ir: QueryIR, previous_ir: QueryIR | None
) -> bool:
    """IR의 기간 값이 사용자가 말한 기간과 같다고 코드로 확인되는가."""
    if ir.period is None:
        return False
    actual = (ir.period.start, ir.period.end)
    stated = [stated_period(text) for text in texts]
    if any(s is None for s in stated):
        return False
    periods = {s for s in stated if s != NO_PERIOD}
    if not periods:  # 기간을 말하지 않았다. 이전 턴의 기간을 그대로 이어받았을 때만 인정한다
        previous = previous_ir.period if previous_ir else None
        return previous is not None and (previous.start, previous.end) == actual
    return periods == {actual}


def group_by_without_request(
    texts: Sequence[str], ir: QueryIR, previous_ir: QueryIR | None
) -> bool:
    """IR에 group_by가 있는데 사용자가 나눠 달라고 하지 않았고 이어받은 것도 아닌가."""
    if not ir.group_by:
        return False
    if any(GROUP_BY_REQUEST.search(text) for text in texts):
        return False
    return previous_ir is None or list(previous_ir.group_by) != list(ir.group_by)


SINGLE_TIME_BASIS_NOTICE = (
    "{metrics}는 {basis} 기준으로만 집계할 수 있어 {basis} 기준으로 조회했습니다."
)


@dataclass(frozen=True)
class JudgeDecision:
    action: Action
    reason_code: str | None = None  # 응답 사유 코드 (CLARIFY, ABSTAIN일 때)
    failure_code: str | None = None  # RETRY일 때 retry_reasons에 쌓을 코드
    message: str = ""  # RETRY면 재해석에 넘길 이유, CLARIFY면 재질문, ABSTAIN이면 보류 이유
    clarify_options: tuple[str, ...] = ()
    error_types: tuple[str, ...] = ()
    applied_rules: tuple[str, ...] = ()  # PASS일 때 답의 근거에 붙일 안내 문구
    override: str | None = None  # Judge 판정을 규칙으로 바꿨으면 그 규칙 이름


@dataclass(frozen=True)
class TimeBasis:
    """지표마다 허용된 기간 기준. 기준이 하나뿐인 지표만 담는다."""

    single: Mapping[str, str]  # 지표 ID → 유일한 시간 차원 ID
    metric_names: Mapping[str, str]
    dimension_names: Mapping[str, str]

    @classmethod
    def from_catalog(cls, catalog: LogicalCatalog) -> TimeBasis:
        time_dims = {
            d_id for d_id, d in catalog.dimensions.items() if isinstance(d, TimeDimension)
        }
        single = {}
        for m_id, metric in catalog.metrics.items():
            bases = {d for d in metric.allowed_filters if d in time_dims}
            if len(bases) == 1:
                single[m_id] = next(iter(bases))
        return cls(
            single=single,
            metric_names={m_id: m.name for m_id, m in catalog.metrics.items()},
            dimension_names={d_id: catalog.dimensions[d_id].name for d_id in time_dims},
        )

    def only_choice(self, ir: QueryIR) -> str | None:
        """IR의 기간 기준이 지표들이 허용하는 유일한 기준이면 그 기준, 아니면 None."""
        if ir.period is None or not ir.metrics:
            return None
        bases = {self.single.get(m) for m in ir.metrics}
        if bases != {ir.period.date_type}:
            return None
        return ir.period.date_type


def apply_rules(
    decision: JudgeDecision, request: JudgeRequest, time_basis: TimeBasis
) -> JudgeDecision:
    """Judge의 판정에 코드 규칙 두 개를 적용한다 (모듈 설명 참고)."""
    ir, previous_ir = request.query_ir, request.previous_ir
    texts = [request.question, *request.confirmed_context]

    if group_by_without_request(texts, ir, previous_ir):
        message = GROUP_BY_MESSAGE.format(group_by=", ".join(ir.group_by))
        if decision.action == "CLARIFY":  # 질문 자체가 모호하다는 판정은 그대로 둔다
            return decision
        errors = decision.error_types if decision.action == "RETRY" else ()
        if "EXTRA_CONDITION" not in errors:
            errors = (*errors, "EXTRA_CONDITION")
        previous = f"{decision.message} " if decision.action == "RETRY" else ""
        return JudgeDecision(
            action="RETRY",
            failure_code=decision.failure_code or "JUDGE_EXTRA_CONDITION",
            message=previous + message,
            error_types=errors,
            override=OVERRIDE_GROUP_BY,
        )

    if decision.action != "RETRY" or decision.error_types != ("TIME_BASIS_CONFUSION",):
        return decision
    basis = time_basis.only_choice(ir)
    if basis is None:
        return decision
    if any(STATED_BASIS.search(text) for text in texts):
        return decision
    if not period_matches_question(texts, ir, previous_ir):
        return decision
    basis_name = time_basis.dimension_names.get(basis, basis)
    metrics = ", ".join(time_basis.metric_names.get(m, m) for m in ir.metrics)
    return JudgeDecision(
        action="PASS",
        message=decision.message,
        error_types=decision.error_types,
        applied_rules=(SINGLE_TIME_BASIS_NOTICE.format(metrics=metrics, basis=basis_name),),
        override=OVERRIDE_SINGLE_TIME_BASIS,
    )


def decide(verdict: JudgeVerdict | None) -> JudgeDecision:
    if verdict is None:
        return JudgeDecision(
            action="ABSTAIN",
            reason_code=ReasonCode.ABSTAIN_JUDGE_FAILED.value,
            message=FAILED_MESSAGE,
        )
    if verdict.verdict == "PASS":
        return JudgeDecision(action="PASS", message=verdict.reason)
    if verdict.verdict == "RETRY":
        return JudgeDecision(
            action="RETRY",
            # 오류가 여러 개면 첫 번째를 코드로 쓰고, 전체는 error_types에 남긴다.
            failure_code=f"JUDGE_{verdict.error_types[0]}",
            message=verdict.reason,
            error_types=tuple(verdict.error_types),
        )
    return JudgeDecision(
        action="CLARIFY",
        reason_code=ReasonCode.CLARIFY_AMBIGUOUS_IR.value,
        message=verdict.reason,
        clarify_options=tuple(verdict.clarify_options),
        error_types=tuple(verdict.error_types),
    )


class JudgeService:
    """그래프 노드가 부를 입구. judge는 claude_judge(...) 또는 테스트용 가짜 함수.

    catalog는 코드 규칙(apply_rules)에서 기간 기준이 하나뿐인 지표를 가려내는 데 쓴다.
    주지 않으면 claude_judge의 기본과 같은 보험 카탈로그를 읽는다.
    """

    def __init__(self, judge: Judge, catalog: LogicalCatalog | None = None) -> None:
        self.judge = judge
        self.time_basis = TimeBasis.from_catalog(catalog or load_catalog(INSURANCE_CATALOG))

    def check(
        self,
        question: str,
        query_ir: QueryIR,
        previous_ir: QueryIR | None = None,
        *,
        confirmed_context: list[str] | None = None,
    ) -> JudgeDecision:
        request = JudgeRequest(
            question=question,
            query_ir=query_ir,
            previous_ir=previous_ir,
            confirmed_context=confirmed_context or [],
        )
        return apply_rules(decide(self.judge(request)), request, self.time_basis)
