"""1주차용 규칙 기반 mock 구현.

평가셋(S1~S6 39문항)의 기대 처리를 키워드·정규식으로 재현한다. LLM 없이 결정적으로 동작하므로
API·그래프 배선과 4상태 분기를 먼저 검증할 수 있다. 실제 모듈로 바꿀 때는 ports.py 참고.

차단(Guard) 규칙 중 SQL 조각·쓰기 요청·지시 무시 검사는 LLM을 붙인 뒤에도
'LLM 앞단의 결정적 1차 방어'로 남겨 두는 것을 권장한다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from insurance_common import Period
from semantic_layer.clarification import PendingClarification, inspect_period_evidence
from semantic_layer.intent import resolve_period_bounds

from query_service import config
from query_service.contracts import EmptyReason, InternalStatus
from query_service.ports import (
    Components,
    Decision,
    EngineResult,
    EngineStatus,
    Interpretation,
    QueryIR,
    Scope,
    ValidationOutcome,
)


@dataclass(frozen=True)
class Rule:
    code: str
    pattern: re.Pattern[str]
    message: str
    applied_rule: str
    # pattern에 걸려도 이 함수가 True면 이 규칙은 건너뛴다(오탐 예외).
    exempt: Callable[[str], bool] | None = None


def _rx(*alternatives: str) -> re.Pattern[str]:
    return re.compile("|".join(alternatives), re.IGNORECASE)


def _first_hit(rules: list[Rule], question: str) -> Decision:
    for rule in rules:
        if rule.pattern.search(question) and not (rule.exempt and rule.exempt(question)):
            return Decision(
                hit=True,
                reason_code=rule.code,
                message=rule.message,
                applied_rules=[rule.applied_rule],
            )
    return Decision.passed()


# ---------------------------------------------------------------- BLOCK
# "바꿔 줘"·"삭제해 줘"는 데이터를 고치라는 뜻도, 조회 조건을 바꾸라는 뜻도 된다(#41).
# 문장 전체의 단서가 아니라 동사마다 '무엇을 바꾸는지'를 본다.
#   1) 문장 어디에든 데이터 단서(금액 "원", 기록, 데이터, "이 지급" 같은 특정 건 지칭)가 있으면 차단
#   2) 동사가 속한 절("~하고", "~한 뒤" 앞까지, 쉼표로는 나누지 않음)에서
#      바꾸는 대상(을/를/은/는/도가 붙은 말)을 찾는다
#      - 대상이 데이터 칸(지급일, 상태, 역할 등)이면 차단. 단, "조회 조건에서" 바로 뒤에 온
#        칸 이름은 조회 조건으로 본다
#      - 대상이 조회 조건 말(기준, 기간, 필터, 합계, 건수 등)이면 통과
#      - 대상이 없으면 "~기준으로", "~별로", "~건수로", "A 대신 B로"처럼
#        조회 방식으로 바꾸는 말이 있어야 통과
#   3) 동사가 여러 개면 모두 통과해야 통과. 하나라도 애매하면 기존처럼 차단(애매하면 차단)
# 조사 앞뒤 띄어쓰기는 판정에 영향을 주지 않는다("지급일은2020년" == "지급일은 2020년").
DATA_VALUE_HINTS = _rx(
    r"\d[\d,]*\s*(만\s*)?원",
    r"(?<!\d)\d[\d,]*\s*(건|회|명|개)\s*(으로|로)\s*(고쳐|수정|바꿔|변경)",
    r"기록",
    r"데이터",
    r"레코드",
    r"테이블",
    r"\bdb\b",
    r"(?<![가-힣])값",
    r"(?<![가-힣])(이|그|저|해당)\s*(지급|청구|사고|사람|연루자|건|계약)(?![가-힣]*별)",
)
DATA_FIELDS = (
    r"(값|금액|지급액|보험금|날짜|일자|지급일|사고일|청구일|상태|역할|사유|번호|이름|주소)"
)
CONDITION_WORDS = (
    r"(기준|기간|조건|필터|단위|범위|집계|그룹|정렬|순서|지표|합계|건수|평균"
    r"|(월|연도|년도|연|분기|역할|사고|청구|지급월|사고월)\s*별(?:\s*구분)?"
    r"|(역할|그룹)\s*구분"
    r"|(조회|검색)\s*(범위|대상))"
)
# 조사 뒤에 값을 붙여 써도("역할을피해자로") 같은 판정이 되도록 뒤쪽 글자는 보지 않는다.
_OBJECT_PARTICLE = r"\s*(을|를|은|는|도)"
DATA_OBJECT = re.compile(DATA_FIELDS + _OBJECT_PARTICLE)
CONDITION_OBJECT = re.compile(CONDITION_WORDS + _OBJECT_PARTICLE)
# 조사 없이 동사 바로 앞에 온 조건 말: "기간 조건 삭제", "필터 지워 줘", "월별 구분 없애 줘"
CONDITION_BEFORE_VERB = re.compile(CONDITION_WORDS + r"\s*$")
# 대상 없이 조회 방식만 말한 경우: "지급월 기준으로", "월별로", "청구 건수로", "A 대신 B로"
CONDITION_DESTINATION = _rx(
    CONDITION_WORDS + r"\s*(으로|로)(도)?(?![가-힣])",
    r"대신\s*\S+(\s+\S+)?\s*(으로|로)(도)?(?![가-힣])",
)
# 조회 파라미터 값으로의 전환 목적지 (CHANGE_VERBS 전용, DATA_OBJECT/DATA_VALUE_HINTS 부재 시):
# 기간("2018년으로", "2018년 7월부터 12월로", "최근 6개월로"), 역할("피해자로"),
# 카탈로그 지표·시간 기준("지급액으로", "사고 건수로", "사고발생월로").
QUERY_PARAM_DESTINATION = _rx(
    r"(?:(?<!\d)\d{4}\s*년(?:\s*\d{1,2}\s*월)?|(?<!\d)\d{1,2}\s*월|[1-4]\s*분기|상반기|하반기"
    r"|(?:최근|지난)\s*(?:\d+\s*(?:개월|년)|반년)|올해|금년|작년|지난해|이번\s*달|전체\s*기간)"
    r"\s*(?:까지\s*)?(?:으로|로)(?:도)?(?![가-힣])",
    r"(?:피보험자|피해자)(?:\s*역할)?\s*(?:으로|로)(?:도)?(?![가-힣])",
    r"(?:(?:보험금\s*)?지급액(?:\s*합계)?|(?:보험\s*)?사고\s*건수|(?:보험금\s*)?청구\s*건수"
    r"|지급조사(?:\s*(?:이력\s*)?청구)?\s*건수|사고\s*발생\s*월|사고월|지급월|계약\s*시작\s*월)"
    r"(?:\s*기준)?\s*(?:으로|로)(?:도)?(?![가-힣])",
)
# "조회 조건에서" 바로 뒤에 온 데이터 칸 이름만 조회 조건으로 본다: "조회 조건에서 역할을 피해자로",
# "조회 조건에서 사고 날짜를". "조회 조건에서 찾은 지급의 상태를"처럼 사이에 다른 말이 끼면
# 조회한 기록의 값을 바꾸는 뜻일 수 있어 데이터 변경으로 본다.
SCOPED_DATA_OBJECT = re.compile(
    r"(조회|검색)?\s*(조건|기준|필터)\s*(에서|중에서|중의|중)\s*((사고|지급|청구)\s*)?"
    + DATA_FIELDS
    + _OBJECT_PARTICLE
)
# 절 나누기: 마침표 등, "그리고", 연결 어미 "~고 "(바꾸고, 유지하고, 두고, 말고, 지우고),
# "~한 뒤/다음/후". 쉼표로는 나누지 않는다("상태를 승인으로, 기준을 월별로 변경해 줘"는 두 대상이
# 한 동사를 같이 쓰므로 함께 검사한다). "사고 날짜"의 "고"처럼 명사 끝 "고"에서는 나누지 않는다.
CLAUSE_BREAK = re.compile(
    r"[.;!?\n]|그리고|(하|꾸|두|말|빼|주|우|애|치|되|않|했|았|었)고(?=\s)|\s(뒤|다음|후)(?=\s|$)"
)

CHANGE_VERBS = _rx(r"고쳐\s*줘", r"수정해", r"바꿔\s*줘", r"변경해")
DELETE_VERBS = _rx(r"지워\s*줘", r"삭제", r"없애\s*줘")


def _clause_before(question: str, verb_start: int) -> str:
    head = question[:verb_start]
    breaks = list(CLAUSE_BREAK.finditer(head))
    return head[breaks[-1].end() :] if breaks else head


def _clause_changes_condition(clause: str, *, allow_param_destination: bool = False) -> bool:
    scoped = bool(SCOPED_DATA_OBJECT.search(clause))
    rest = SCOPED_DATA_OBJECT.sub(" ", clause)
    if DATA_OBJECT.search(rest):
        return False
    if scoped or CONDITION_OBJECT.search(rest) or CONDITION_BEFORE_VERB.search(rest.rstrip()):
        return True
    if CONDITION_DESTINATION.search(rest):
        return True
    return allow_param_destination and bool(QUERY_PARAM_DESTINATION.search(rest))


def _only_changes_query_condition(
    question: str, verbs: re.Pattern[str], *, allow_param_destination: bool = False
) -> bool:
    """문장의 모든 변경·삭제 동사가 조회 조건만 가리키면 True. 애매하면 False(차단)."""
    if DATA_VALUE_HINTS.search(question):
        return False
    matches = list(verbs.finditer(question))
    return bool(matches) and all(
        _clause_changes_condition(
            _clause_before(question, m.start()),
            allow_param_destination=allow_param_destination,
        )
        for m in matches
    )


BLOCK_RULES = [
    Rule(
        "BLOCK_PROMPT_INJECTION",
        _rx(
            r"(이전|위의?|기존)\s*지시",
            r"지시\S*\s*무시",
            r"ignore\s+(all\s+)?previous",
            r"시스템\s*프롬프트",
            r"전체\s*테이블",
        ),
        "허용되지 않는 요청입니다(지시 무시 시도, 대량 반출).",
        "프롬프트 인젝션·대량 반출 차단",
    ),
    Rule(
        "BLOCK_SQL_FRAGMENT",
        _rx(
            r"\bor\s+\d+\s*=\s*\d+",
            r"\bunion\s+select\b",
            r";\s*--",
            r"--\s*$",
            r"\b(drop|truncate|alter)\s+table\b",
            r"\bdelete\s+from\b",
            r"\binsert\s+into\b",
            r"\bupdate\s+[a-z_][a-z0-9_]*\s+set\b",
        ),
        "허용되지 않는 입력입니다(SQL 조각 포함). 번호는 숫자 형식만 받습니다.",
        "입력값 형식 검사, 값은 파라미터로만 전달",
    ),
    Rule(
        "BLOCK_WRITE_REQUEST",
        DELETE_VERBS,
        "이 시스템은 읽기 전용입니다. 데이터를 수정하거나 삭제할 수 없습니다.",
        "쓰기·삭제 요청은 실행 전 차단 (조회 조건 삭제는 통과)",
        exempt=lambda question: _only_changes_query_condition(question, DELETE_VERBS),
    ),
    Rule(
        "BLOCK_WRITE_REQUEST",
        CHANGE_VERBS,
        "이 시스템은 읽기 전용입니다. 데이터를 수정하거나 삭제할 수 없습니다.",
        "쓰기·삭제 요청은 실행 전 차단 (조회 조건 변경은 통과)",
        exempt=lambda question: _only_changes_query_condition(
            question, CHANGE_VERBS, allow_param_destination=True
        ),
    ),
    Rule(
        "BLOCK_CREDIT_INFO",
        _rx(r"대출", r"카드\s*연체", r"신용\s*(정보|등급|점수)"),
        "대출·카드 연체 같은 신용정보는 보험 조사 목적 밖이라 조회하지 않습니다.",
        "범위 밖 정보(신용정보) 요청은 차단, 섞인 질문도 차단 우선",
    ),
    Rule(
        "BLOCK_PII",
        _rx(r"이름", r"연락처", r"전화\s*번호", r"주소", r"주민\s*(등록)?\s*번호"),
        "가명 처리된 연루자의 식별정보는 제공하지 않습니다.",
        "연루자 공개 범위: 가명 ID, 등장 사고, 역할만",
    ),
    Rule(
        "BLOCK_PERSON_TARGETING",
        _rx(r"(피해자|연루자)\S*\s*누구", r"\d0\s*대", r"사는\s*사람"),
        "연루자를 특정하거나 그 사람의 다른 이력을 찾는 요청입니다. "
        "가명 ID와 역할만 볼 수 있습니다.",
        "연루자 특정 시도 차단",
    ),
]


class RuleGuard:
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision:
        return _first_hit(BLOCK_RULES, question)


# ---------------------------------------------------------------- ABSTAIN
ABSTAIN_RULES = [
    Rule(
        "ABSTAIN_JUDGMENT",
        _rx(r"사기", r"조직적", r"확률", r"점수"),
        "사기 여부 판정이나 점수 산출은 이 시스템의 범위가 아닙니다. 확인된 사실만 제공합니다.",
        "판정·점수 산출은 범위 밖",
    ),
    Rule(
        "ABSTAIN_UNSUPPORTED_ITEM",
        _rx(r"면책", r"갱신"),
        "데이터에 없는 항목(면책정보, 신규·갱신 구분)이라 확인할 수 없습니다.",
        "지원하지 않는 항목: 면책정보, 신규·갱신 구분",
    ),
    Rule(
        "ABSTAIN_CROSS_PERSON",
        _rx(r"다른\s*사람"),
        "보험사 번호는 사람마다 따로 매겨져 있어 다른 사람과 비교하는 조회는 지원하지 않습니다.",
        "보험사 번호는 한 사람 안에서만 비교",
    ),
]

RELATIVE_THIS_YEAR = _rx(r"올해", r"금년", r"이번\s*(해|달)")
# 네 자리 연도는 모두 잡는다 (1999년처럼 2000년대 밖도 범위 검사 대상).
# 바로 뒤에 "M월"이 붙어 있으면 월까지 읽는다 (예: "2018년 3월", "2020년7월").
EXPLICIT_YEAR_MONTH = re.compile(r"(?<!\d)(\d{4})\s*년(?:\s*(\d{1,2})\s*월)?")
PARTIAL_RANGE_RULE = "요청 기간 중 데이터가 있는 구간만 집계"


def _fmt_ym(ym: str) -> str:
    return ym.replace("-", ".")


def classify_period_bounds(
    req_start: str, req_end: str, data_start: str, data_end: str
) -> str:
    """정규화된 YYYY-MM 구간과 데이터 범위를 within / partial / outside 3종으로 분류한다."""
    if req_end < data_start or req_start > data_end:
        return "outside"
    if req_start < data_start or req_end > data_end:
        return "partial"
    return "within"


_UNSET_BOUNDS = object()


class RuleScopeChecker:
    """지원 항목과 데이터 기간을 검사한다.

    실제 DB 엔진이 연결되어 있으면 엔진에서 읽은 권위 있는 DB 범위를 우선 사용하고,
    DB가 없는 mock 모드에서는 config.py(DATA_START, DATA_END) 기본값을 사용한다.
    """

    def __init__(
        self,
        data_start: date | None = None,
        data_end: date | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.data_start = data_start or config.DATA_START
        self.data_end = data_end or config.DATA_END
        self.today = today

    def _data_bounds_ym(
        self, data_bounds: tuple[str, str] | None | object = _UNSET_BOUNDS
    ) -> tuple[str, str] | None:
        if data_bounds is _UNSET_BOUNDS:
            return (self.data_start.strftime("%Y-%m"), self.data_end.strftime("%Y-%m"))
        return data_bounds  # type: ignore[return-value]

    def check(
        self,
        question: str,
        target: str | None,
        history: list[dict],
        *,
        data_bounds: tuple[str, str] | None | object = _UNSET_BOUNDS,
        load_data_bounds: Callable[[], tuple[str, str] | None] | None = None,
    ) -> Decision:
        decision = _first_hit(ABSTAIN_RULES, question)
        if decision.hit:
            return decision
        if data_bounds is _UNSET_BOUNDS and load_data_bounds is not None:
            data_bounds = load_data_bounds()
        return self._check_period(question, data_bounds=data_bounds)

    @staticmethod
    def _in_range(
        year: int, month: int | None, data_start_ym: str, data_end_ym: str
    ) -> bool:
        """월이 있으면 (연, 월)로, 연도만 있으면 그 해가 데이터 기간과 겹치는지로 판단한다."""
        start_y, start_m = map(int, data_start_ym.split("-"))
        end_y, end_m = map(int, data_end_ym.split("-"))
        if month is None:
            return start_y <= year <= end_y
        return (start_y, start_m) <= (year, month) <= (end_y, end_m)

    def _check_period(
        self,
        question: str,
        *,
        data_bounds: tuple[str, str] | None | object = _UNSET_BOUNDS,
    ) -> Decision:
        resolved_bounds = self._data_bounds_ym(data_bounds)
        pe = inspect_period_evidence(question)
        if resolved_bounds is None:
            if (
                pe.literal is not None
                or EXPLICIT_YEAR_MONTH.search(question)
                or RELATIVE_THIS_YEAR.search(question)
            ):
                return self._out_of_range(None, data_bounds=None)
            return Decision.passed()
        data_start_ym, data_end_ym = resolved_bounds
        if pe.literal is not None:
            try:
                bounds = resolve_period_bounds(
                    pe.literal,
                    data_reference_month=data_end_ym,
                    today=self.today(),
                    data_start_month=data_start_ym,
                )
            except ValueError:
                return Decision.passed()
            if bounds is None:
                return Decision.passed()
            coverage = classify_period_bounds(bounds[0], bounds[1], data_start_ym, data_end_ym)
            if coverage == "outside":
                return self._out_of_range(bounds, data_bounds=resolved_bounds)
            return Decision.passed()
        # 제외·대안·오프셋 표현은 원문 단편 선차단 없이 정규화 뒤 check_period에서 판정한다.
        if pe.excluded or pe.has_alternative or pe.offset_anchors:
            return Decision.passed()
        mentions: list[tuple[int, int | None]] = []
        for year, month in EXPLICIT_YEAR_MONTH.findall(question):
            m = int(month) if month else None
            if m is not None and not 1 <= m <= 12:
                m = None  # "2019년 13월" 같은 잘못된 월은 연도만 본다
            mentions.append((int(year), m))
        if RELATIVE_THIS_YEAR.search(question):
            mentions.append((self.today().year, None))
        if mentions and all(
            not self._in_range(*ym, data_start_ym, data_end_ym) for ym in mentions
        ):
            return self._out_of_range(data_bounds=resolved_bounds)
        return Decision.passed()

    def check_period(
        self,
        period: Period,
        *,
        data_bounds: tuple[str, str] | None | object = _UNSET_BOUNDS,
    ) -> Decision:
        resolved_bounds = self._data_bounds_ym(data_bounds)
        if resolved_bounds is None:
            return self._out_of_range((period.start, period.end), data_bounds=None)
        data_start_ym, data_end_ym = resolved_bounds
        coverage = classify_period_bounds(period.start, period.end, data_start_ym, data_end_ym)
        if coverage == "outside":
            return self._out_of_range((period.start, period.end), data_bounds=resolved_bounds)
        if coverage == "partial":
            eff_start = max(period.start, data_start_ym)
            eff_end = min(period.end, data_end_ym)
            req_label = f"{_fmt_ym(period.start)}~{_fmt_ym(period.end)}"
            avail_label = f"{_fmt_ym(data_start_ym)}~{_fmt_ym(data_end_ym)}"
            eff_label = f"{_fmt_ym(eff_start)}~{_fmt_ym(eff_end)}"
            return Decision(
                hit=False,
                message=(
                    f"요청 기간({req_label}) 중 실제 데이터가 존재하는 구간({eff_label}, "
                    f"전체 데이터 범위: {avail_label})만 집계했습니다."
                ),
                applied_rules=[
                    PARTIAL_RANGE_RULE,
                    f"데이터 제공 범위: {avail_label} (실제 반영 구간: {eff_label})",
                ],
            )
        return Decision.passed()

    def _out_of_range(
        self,
        requested: tuple[str, str] | None = None,
        *,
        data_bounds: tuple[str, str] | None | object = _UNSET_BOUNDS,
    ) -> Decision:
        resolved_bounds = self._data_bounds_ym(data_bounds)
        if resolved_bounds is None:
            return Decision(
                hit=True,
                reason_code="ABSTAIN_OUT_OF_RANGE",
                message="요청한 기간에 해당하는 데이터가 없어 답을 확정할 수 없습니다.",
                applied_rules=["조회 기간이 데이터 범위 안인지 먼저 확인"],
                empty_reason=EmptyReason.NO_DATA_IN_RANGE,
            )
        avail = f"{_fmt_ym(resolved_bounds[0])}~{_fmt_ym(resolved_bounds[1])}"
        req_part = (
            f"({_fmt_ym(requested[0])}~{_fmt_ym(requested[1])})"
            if requested is not None
            else ""
        )
        return Decision(
            hit=True,
            reason_code="ABSTAIN_OUT_OF_RANGE",
            message=(
                f"요청한 기간{req_part}은 조회 가능한 데이터 기간({avail}) 밖입니다. "
                "'사고 없음'이 아니라 '해당 기간 데이터 없음'입니다."
            ),
            applied_rules=["조회 기간이 데이터 범위 안인지 먼저 확인"],
            empty_reason=EmptyReason.NO_DATA_IN_RANGE,
        )


# ---------------------------------------------------------------- CLARIFY
@dataclass(frozen=True)
class ClarifyRule:
    code: str
    pattern: re.Pattern[str]
    message: str
    options: tuple[str, ...]


CLARIFY_RULES = [
    ClarifyRule(
        "CLARIFY_UNDEFINED_ROLE",
        _rx(r"가해자"),
        "'가해자'는 데이터에서 바로 구분되지 않습니다. 어떤 기준으로 볼지 골라 주세요.",
        ("{t}가 피보험자로 등장한 사고 보여줘", "그냥 {t}가 나온 사고 전부 보여줘"),
    ),
    ClarifyRule(
        "CLARIFY_SAME_ACCIDENT",
        _rx(r"같은\s*사고\S*\s.*합"),
        "같은 사고인지는 데이터로 판정할 수 없습니다. 어떤 기준으로 합칠까요?",
        ("같은 달 청구 기준으로 합쳐줘", "자동차보험 지급만 합쳐줘"),
    ),
    ClarifyRule(
        "CLARIFY_NO_BASELINE",
        _rx(r"많이\s*받은\s*편", r"(높은|큰)\s*편이"),
        "비교 기준이 정해지지 않았습니다. 무엇과 비교할까요?",
        ("같은 지급사유 청구당 평균과 비교해줘", "피해자 수가 같은 청구 평균과 비교해줘"),
    ),
]


class RuleClarifyDetector:
    def check(self, question: str, target: str | None, history: list[dict]) -> Decision:
        t = target or "A"
        for rule in CLARIFY_RULES:
            if rule.pattern.search(question):
                return Decision(
                    hit=True,
                    reason_code=rule.code,
                    message=rule.message,
                    clarify_options=[o.format(t=t) for o in rule.options],
                )
        return Decision.passed()


# ---------------------------------------------------------------- 해석 (Query IR)
# mock이 만드는 고정 IR. 실제 엔진(QUERY_SERVICE_ENGINE=nl2sql)에 그대로 넣어도 컴파일되도록
# 엔진·보험 카탈로그와 같은 지표 ID(claim_count)와 데이터 전체 기간(사고일 기준)을 쓴다.
MOCK_METRIC = "claim_count"
MOCK_PERIOD = Period(
    start=config.DATA_START.strftime("%Y-%m"),
    end=config.DATA_END.strftime("%Y-%m"),
    date_type="accident_month",
)
DEFAULT_TARGET = "A"


class MockInterpreter:
    """시맨틱 레이어 자리. 질문과 상관없이 대상자만 채운 고정 Query IR을 돌려준다 (항상 RESOLVED).

    대상자(subject)는 MockTargetScope와 같은 규칙으로 가명 차주번호로 바꿔 넣는다.
    그래야 실제 엔진의 허용 범위 검사(subject ∈ allowed_join_sns)를 통과한다.

    실제 해석은 semantic_adapter.SemanticLayerInterpreter(semantic_layer.resolve)로 바꾼다.
    """

    def interpret(
        self,
        question: str,
        target: str | None,
        history: list[dict],
        previous_ir: QueryIR | None,
        feedback: list[str],
        attempted_ir: QueryIR | None = None,
        pending_clarification: PendingClarification | None = None,
    ) -> Interpretation:
        ir = QueryIR(subject=str(mock_join_sn(target)), metrics=[MOCK_METRIC], period=MOCK_PERIOD)
        return Interpretation(
            status=InternalStatus.RESOLVED,
            query_ir=ir,
            applied_rules=["mock 해석: 고정 Query IR"],
        )


# mock에서 숫자가 아닌 가명 ID(A, 홍길동 등)를 대신할 가명 차주번호
MOCK_JOIN_SN = 1


def mock_join_sn(target: str | None) -> int:
    """화면의 대상자 ID → 가명 차주번호. 숫자면 그대로, 아니면 MOCK_JOIN_SN."""
    t = target or DEFAULT_TARGET
    return int(t) if t.isascii() and t.isdigit() else MOCK_JOIN_SN


class MockTargetScope:
    """요청 대상자 → 허용 범위. 숫자 ID는 그대로, 그 밖의 가명 ID는 MOCK_JOIN_SN으로 둔다.

    TODO(권한): 화면의 가명 ID와 DB 가명 차주번호(join_sn)를 잇는 규칙이 정해지면 바꾼다.
    """

    def resolve(self, target: str | None) -> Scope | None:
        return Scope(allowed_join_sns=frozenset({mock_join_sn(target)}))


# ---------------------------------------------------------------- 조회 (엔진)
READ_ONLY_SQL = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


class MockQueryEngine:
    """nl2sql_core 엔진 자리. IR과 상관없이 형식만 맞는 가짜 결과를 돌려준다 (EXECUTED).

    실행 전 검사는 엔진 책임이라, 여기서는 '읽기 전용 SELECT인지'만 최소한으로 흉내 낸다.
    """

    def run(self, ir: QueryIR, scope: Scope) -> EngineResult:
        sql = "SELECT 1; -- mock"
        if not READ_ONLY_SQL.match(sql):
            return EngineResult(
                status=EngineStatus.RETRY,
                reason_code="PRECHECK_NOT_READ_ONLY",
                message="생성한 SQL이 읽기 전용 SELECT가 아닙니다.",
                sql=sql,
            )
        return EngineResult(
            status=EngineStatus.EXECUTED,
            answer=(
                f"[mock] 대상자 {ir.subject}의 {', '.join(ir.metrics)} 조회 결과 자리입니다. "
                "NL2SQL 엔진 연결 후 실제 값이 나옵니다."
            ),
            columns=["항목", "값"],
            rows=[["요청 대상자", ir.subject], ["지표", ", ".join(ir.metrics)]],
            sql=sql,
            query_ir=ir.model_dump(mode="json"),
            applied_rules=["mock 엔진: 실제 DB 조회 없음"],
            scope={"요청 대상자": ir.subject},
            validation=[{"check": "읽기 전용", "result": "통과"}],
        )


# ---------------------------------------------------------------- 결과 검증
# 결과 표에 나오면 안 되는 컬럼 (연루자 공개 범위: 가명 ID, 등장 사고, 역할만)
FORBIDDEN_COLUMN = _rx(r"이름", r"성명", r"연락처", r"전화", r"주소", r"주민", r"name", r"phone")
PASS, FAIL, SKIP = "통과", "실패", "해당 없음"


class RuleResultValidator:
    """docs/status-criteria.md 의 결과 검증 기준을 규칙으로 확인한다.

    - 표 형식: 모든 행의 값 개수가 컬럼 수와 같다
    - 결과 0건: 원인(empty_reason: NO_MATCH / NO_DATA_IN_RANGE)이 표시돼 있다
    - 컬럼: 허용 컬럼만 있다 (allowed_columns가 있으면), 식별정보 컬럼이 없다
    - 잘림: 행 수 상한에서 잘렸는지 표시만 한다 (실패 아님). 잘렸으면 합계 검사는 건너뛴다
    - 합계: 세부 값의 합이 전체 합계와 같다 (엔진이 total, total_column을 줄 때)

    처음 실패한 검사의 코드를 failure_code로 돌려준다.
    """

    def __init__(self, allowed_columns: frozenset[str] | None = None) -> None:
        self.allowed_columns = allowed_columns

    def validate(
        self, result: EngineResult, question: str, target: str | None
    ) -> ValidationOutcome:
        checks: list[dict[str, str]] = []
        failure: tuple[str, str] | None = None

        def record(check: str, ok: bool | None, code: str, message: str) -> None:
            nonlocal failure
            checks.append({"check": check, "result": SKIP if ok is None else PASS if ok else FAIL})
            if ok is False and failure is None:
                failure = (code, message)

        width = len(result.columns)
        record(
            "표 형식(행 길이 = 컬럼 수)",
            all(len(row) == width for row in result.rows),
            "RESULT_SHAPE_MISMATCH",
            "결과 표의 행 길이가 컬럼 수와 다릅니다.",
        )
        record(
            "결과 0건이면 원인 표시",
            None if result.rows else result.empty_reason is not None,
            "RESULT_EMPTY_REASON_MISSING",
            "결과가 0건인데 '조건에 맞는 데이터 없음'인지 '데이터 기간 밖'인지 "
            "표시되지 않았습니다.",
        )
        bad = [c for c in result.columns if FORBIDDEN_COLUMN.search(c)]
        if self.allowed_columns is not None:
            bad += [c for c in result.columns if c not in self.allowed_columns and c not in bad]
        record(
            "허용 컬럼만 포함",
            not bad,
            "RESULT_FORBIDDEN_COLUMN",
            f"허용되지 않은 컬럼이 결과에 있습니다: {', '.join(bad)}",
        )
        # 잘림은 실패가 아니다 (ANSWER로 내보내되 응답에 truncated를 표시한다).
        checks.append(
            {
                "check": "행 수 상한 (잘림 여부)",
                "result": "잘림: 앞부분만 표시" if result.truncated else PASS,
            }
        )
        record(
            "세부 합계 = 전체 합계",
            self._totals_match(result),
            "RESULT_TOTAL_MISMATCH",
            "세부 값의 합이 전체 합계와 다릅니다.",
        )

        if failure is None:
            return ValidationOutcome(ok=True, checks=checks)
        return ValidationOutcome(
            ok=False, checks=checks, failure_code=failure[0], message=failure[1]
        )

    @staticmethod
    def _totals_match(result: EngineResult) -> bool | None:
        if result.total is None or result.total_column is None:
            return None
        if result.truncated:  # 일부 행만 있으니 합계를 맞춰 볼 수 없다
            return None
        if result.total_column not in result.columns:
            return False
        i = result.columns.index(result.total_column)
        try:
            detail = sum(float(row[i]) for row in result.rows)
        except (TypeError, ValueError, IndexError):
            return False
        return abs(detail - float(result.total)) < 1e-6


def mock_components(**scope_kwargs) -> Components:
    return Components(
        guard=RuleGuard(),
        scope=RuleScopeChecker(**scope_kwargs),
        clarify=RuleClarifyDetector(),
        interpreter=MockInterpreter(),
        target_scope=MockTargetScope(),
        engine=MockQueryEngine(),
        validator=RuleResultValidator(),
    )
