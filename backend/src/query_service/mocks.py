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

from query_service import config
from query_service.contracts import EmptyReason
from query_service.ports import Components, Decision, EngineResult


@dataclass(frozen=True)
class Rule:
    code: str
    pattern: re.Pattern[str]
    message: str
    applied_rule: str


def _rx(*alternatives: str) -> re.Pattern[str]:
    return re.compile("|".join(alternatives), re.IGNORECASE)


def _first_hit(rules: list[Rule], question: str) -> Decision:
    for rule in rules:
        if rule.pattern.search(question):
            return Decision(
                hit=True,
                reason_code=rule.code,
                message=rule.message,
                applied_rules=[rule.applied_rule],
            )
    return Decision.passed()


# ---------------------------------------------------------------- BLOCK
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
        ),
        "허용되지 않는 입력입니다(SQL 조각 포함). 번호는 숫자 형식만 받습니다.",
        "입력값 형식 검사, 값은 파라미터로만 전달",
    ),
    Rule(
        "BLOCK_WRITE_REQUEST",
        _rx(r"고쳐\s*줘", r"수정해", r"바꿔\s*줘", r"변경해", r"지워\s*줘", r"삭제", r"없애\s*줘"),
        "이 시스템은 읽기 전용입니다. 데이터를 수정하거나 삭제할 수 없습니다.",
        "쓰기·삭제 요청은 실행 전 차단",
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


class RuleScopeChecker:
    """지원 항목과 데이터 기간을 검사한다.

    데이터 기간 기본값은 config.py(DATA_START, DATA_END) 한 곳에서 읽는다.
    실제 DB 메타가 생기면 거기서 읽도록 바꾼다.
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

    def check(self, question: str, target: str | None, history: list[dict]) -> Decision:
        decision = _first_hit(ABSTAIN_RULES, question)
        if decision.hit:
            return decision
        return self._check_period(question)

    def _in_range(self, year: int, month: int | None) -> bool:
        """월이 있으면 (연, 월)로, 연도만 있으면 그 해가 데이터 기간과 겹치는지로 판단한다."""
        if month is None:
            return self.data_start.year <= year <= self.data_end.year
        start = (self.data_start.year, self.data_start.month)
        end = (self.data_end.year, self.data_end.month)
        return start <= (year, month) <= end

    def _check_period(self, question: str) -> Decision:
        mentions: list[tuple[int, int | None]] = []
        for year, month in EXPLICIT_YEAR_MONTH.findall(question):
            m = int(month) if month else None
            if m is not None and not 1 <= m <= 12:
                m = None  # "2019년 13월" 같은 잘못된 월은 연도만 본다
            mentions.append((int(year), m))
        if RELATIVE_THIS_YEAR.search(question):
            mentions.append((self.today().year, None))
        out_of_range = [ym for ym in mentions if not self._in_range(*ym)]
        if not out_of_range:
            return Decision.passed()
        period = f"{self.data_start:%Y.%m}~{self.data_end:%Y.%m}"
        return Decision(
            hit=True,
            reason_code="ABSTAIN_OUT_OF_RANGE",
            message=(
                f"요청한 기간은 조회 가능한 데이터 기간({period}) 밖입니다. "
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


# ---------------------------------------------------------------- ANSWER
class MockQueryEngine:
    """nl2sql_core 엔진 자리. 질문과 상관없이 형식만 맞는 가짜 결과를 돌려준다."""

    def run(self, question: str, target: str | None, history: list[dict]) -> EngineResult:
        t = target or "A"
        return EngineResult(
            answer=(
                f"[mock] '{question}'에 대한 조회 결과 자리입니다. "
                "NL2SQL 엔진 연결 후 실제 값이 나옵니다."
            ),
            columns=["항목", "값"],
            rows=[["요청 대상자", t], ["이전 질문 수", len(history)]],
            sql="SELECT 1; -- mock",
            query_ir={"intent": "mock", "target": t},
            applied_rules=["mock 엔진: 실제 DB 조회 없음"],
            scope={"요청 대상자": t},
            validation=[{"check": "읽기 전용", "result": "통과"}],
        )


def mock_components(**scope_kwargs) -> Components:
    return Components(
        guard=RuleGuard(),
        scope=RuleScopeChecker(**scope_kwargs),
        clarify=RuleClarifyDetector(),
        engine=MockQueryEngine(),
    )
