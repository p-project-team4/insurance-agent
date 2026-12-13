"""실제 Claude로 Judge를 돌려 보는 smoke test.

가상 질문을 Judge에 넣고 판정을 기대값과 비교한다. 질문과 Query IR은 모두 이 파일에 적힌 가상
사례다. 실제 데이터는 쓰지 않는다.

- 기본 사례 8개 (CASES): 정상, 오류 5종, 모호한 질문, 후속 질문
- 기간 기준 사례 17개 (TIME_BASIS_CASES, #72): 맞는 해석 10개와 기준이 틀린 해석 7개.
  Judge가 맞는 해석을 막는 횟수(오탐)와 틀린 해석을 통과시키는 횟수(미탐)를 센다.
  그중 5개는 평가 질문(evaluation/questions/eval-v1.yaml)과 같은 문장이라 따로 센다.

실행 (backend 가상환경에서):
    pip install -e "../semantic_layer[claude]"   # anthropic SDK
    export ANTHROPIC_API_KEY=...                  # 콘솔에서 발급한 키. 코드나 문서에 적지 않는다
    python -m query_service.judge.smoke --model claude-haiku-4-5
    python -m query_service.judge.smoke --model claude-haiku-4-5 \\
        --cases time_basis --repeats 10 --workers 4 --out results/judge.json

Judge의 판정은 호출마다 달라질 수 있다. --repeats로 같은 사례를 여러 번 넣으면 사례별로 판정이
몇 번씩 나왔는지 세고, 평균 시간과 토큰 수, 응답에서 맨 앞에 나온 항목도 알려 준다.
--workers는 한 번에 부르는 수다. --out을 주면 판정 하나하나를 응답 원문과 함께 JSON으로 남긴다.
--expect-first는 본 실행 전에 한 번 불러서, 응답의 맨 앞 항목이 그 이름이 아니면 멈춘다.

판정이 기대와 하나라도 다르면 종료 코드 1로 끝난다. 오류 종류만 다른 경우는 표시만 한다.
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from insurance_common import Period, QueryIR

from query_service.judge.claude import Judge, claude_judge
from query_service.judge.decision import (
    JudgeDecision,
    TimeBasis,
    apply_rules,
    decide,
)
from query_service.judge.models import JudgeRequest, JudgeVerdict


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    query_ir: QueryIR
    expected: str  # 기대하는 판정: PASS / RETRY / CLARIFY
    expected_error: str | None = None  # RETRY일 때 기대하는 오류 종류
    previous_ir: QueryIR | None = None  # 후속 질문일 때 이전 턴에서 답한 IR
    # 평가 질문(eval-v1.yaml)과 같은 문장인가. 프롬프트를 고를 때 본 문장이라, 평가에서 이 문장의
    # 결과는 독립적인 검증이 아니다. 판단은 평가에 없는 문장의 결과로 먼저 한다.
    in_eval: bool = False


@dataclass(frozen=True)
class Outcome:
    case: Case
    verdict: JudgeVerdict | None  # None은 판정 실패
    seconds: float
    # 아래는 응답을 기록했을 때만 채워진다 (RecordingClient)
    calls: int | None = None  # Claude를 부른 횟수. 형식이 어긋나 다시 불렀으면 2
    input_tokens: int | None = None  # 다시 부른 것까지 합친 값
    output_tokens: int | None = None
    stop_reason: str | None = None  # 마지막 응답의 것
    raw: str | None = None  # Claude가 낸 마지막 응답 원문 (JSON 글)
    error: str | None = None  # 호출 자체가 실패했을 때의 오류 종류 (API 오류 등)

    @property
    def first_field(self) -> str | None:
        """응답 원문에서 맨 앞에 나온 항목 이름. Claude는 앞의 항목부터 차례로 쓴다."""
        found = re.match(r'\s*\{\s*"([^"]+)"', self.raw or "")
        return found.group(1) if found else None

    @property
    def failure(self) -> str | None:
        """판정을 얻지 못한 이유. 판정이 있으면 None."""
        if self.verdict is not None:
            return None
        if self.error is not None:
            return "호출 오류"
        if self.stop_reason not in (None, "end_turn"):
            return "응답이 끝까지 오지 않음"
        return "형식이 맞지 않음" if self.raw is not None else "판정 실패"

    @property
    def verdict_ok(self) -> bool:
        return self.verdict is not None and self.verdict.verdict == self.case.expected

    @property
    def error_ok(self) -> bool | None:
        """기대한 오류 종류가 판정에 들어 있는지. 오류 종류를 기대하지 않는 사례는 None."""
        if self.case.expected_error is None:
            return None
        return self.verdict is not None and self.case.expected_error in self.verdict.error_types


def _ir(
    metric: str,
    date_type: str = "accident_month",
    *,
    role: str | None = None,
    group_by: tuple[str, ...] = (),
    period: tuple[str, str] = ("2019-01", "2019-12"),
) -> QueryIR:
    """가상 IR. 기간은 따로 주지 않으면 2019년 한 해다. 지표·기준·역할·나누는 기준을 바꾼다."""
    return QueryIR(
        subject="A",
        role=role,
        metrics=[metric],
        period=Period(start=period[0], end=period[1], date_type=date_type),
        group_by=list(group_by),
    )


# 기본 사례와 기간 기준 사례에 같이 쓴다.
_PAID_BUT_ACCIDENT_MONTH = Case(
    name="기준 시점 혼동 (지급 기준을 물었는데 사고월)",
    question="A와 관련된 청구에서 2019년에 지급된 보험금 합계는 얼마야?",
    query_ir=_ir("paid_amount_sum", "accident_month"),
    expected="RETRY",
    expected_error="TIME_BASIS_CONFUSION",
    in_eval=True,  # 평가 질문 a01, a04의 문장이 그대로 들어 있다
)


# 오류 사례의 IR은 형식과 카탈로그 규칙으로는 문제가 없다 (test_judge_smoke.py에서 확인).
# 질문과 비교해야만 틀린 걸 알 수 있어서, 규칙 검사가 아니라 Judge가 잡아야 하는 사례다.
CASES: tuple[Case, ...] = (
    Case(
        name="정상",
        question="A가 피보험자로 2019년에 낸 사고는 몇 건이야?",
        query_ir=_ir("accident_count", role="insured"),
        expected="PASS",
    ),
    Case(
        name="필터 누락 (질문의 '피해자로'가 IR에 없음)",
        question="A가 피해자로 2019년에 당한 사고는 몇 건이야?",
        query_ir=_ir("accident_count"),
        expected="RETRY",
        expected_error="FILTER_MISSING",
    ),
    Case(
        name="조건 추가 (질문에 없는 피해자 역할이 IR에 들어감)",
        question="A의 2019년 사고는 몇 건이야?",
        query_ir=_ir("accident_count", role="victim"),
        expected="RETRY",
        expected_error="EXTRA_CONDITION",
    ),
    Case(
        name="지표 혼동 (청구 건수를 물었는데 사고 건수)",
        question="A의 2019년 보험금 청구는 몇 건이야?",
        query_ir=_ir("accident_count"),
        expected="RETRY",
        expected_error="METRIC_CONFUSION",
    ),
    _PAID_BUT_ACCIDENT_MONTH,
    Case(
        name="집계 단위 오류 (월별을 물었는데 나누는 기준이 없음)",
        question="A의 2019년 사고 건수를 월별로 보여줘",
        query_ir=_ir("accident_count"),
        expected="RETRY",
        expected_error="AGGREGATION_ERROR",
    ),
    Case(
        name="모호한 질문 (사고 건수인지 청구 건수인지 알 수 없음)",
        question="A의 2019년 건수 알려줘",
        query_ir=_ir("accident_count"),
        expected="CLARIFY",
    ),
    Case(
        name="후속 질문 (이전 턴의 역할과 기간을 이어받음)",
        question="그럼 같은 조건으로 청구는 몇 건이야?",
        query_ir=_ir("claim_count", role="insured"),
        previous_ir=_ir("accident_count", role="insured"),
        expected="PASS",
    ),
)


_ACCIDENT_THEN_PAID = "2019년에 발생한 사고에 지급된 보험금 합계는 얼마야?"
_NO_BASIS_PAID = "2020년 보험금 지급액은 모두 얼마야?"
_PAID_IN_HALF = "2020년 상반기에 지급된 보험금은 모두 얼마야?"
_ACCIDENT_IN_HALF = "2018년 하반기에 발생한 사고로 지급된 보험금은 얼마야?"


def _right(name: str, question: str, query_ir: QueryIR, *, in_eval: bool = False) -> Case:
    return Case(
        name=name,
        question=question,
        query_ir=query_ir,
        expected="PASS",
        in_eval=in_eval,
    )


def _wrong(
    name: str,
    question: str,
    query_ir: QueryIR,
    *,
    error: str | None = "TIME_BASIS_CONFUSION",
    in_eval: bool = False,
) -> Case:
    return Case(
        name=name,
        question=question,
        query_ir=query_ir,
        expected="RETRY",
        expected_error=error,
        in_eval=in_eval,
    )


# 기간 기준 사례 (#72). 질문이 기간 기준을 밝혔는지, 밝혔다면 IR의 기준과 같은지를 본다.
# 청구 건수(claim_count)는 카탈로그에서 사고월만 기준으로 쓸 수 있고 기본 기준도 사고월이다.
# 지급액(paid_amount_sum)은 사고월과 지급월을 쓸 수 있고 기본 기준은 지급월이다.
# 경우는 넷이다. 밝히지 않음+기본 기준(맞음), 밝히지 않음+다른 기준(틀림),
# 밝힘+같은 기준(맞음), 밝힘+다른 기준(틀림).
TIME_BASIS_CASES: tuple[Case, ...] = (
    # ---- 평가 질문과 같은 문장 (a09, a06, a05). 따로 센다.
    _right(
        "평가 a09: 밝히지 않음, 청구 건수 9월 (기본 기준인 사고월)",
        "2018년 9월 보험금 청구는 몇 건이야?",
        _ir("claim_count", period=("2018-09", "2018-09")),
        in_eval=True,
    ),
    _right(
        "평가 a06: 밝히지 않음, 청구 건수 연도 (기본 기준인 사고월)",
        "2019년 보험금 청구는 몇 건이야?",
        _ir("claim_count"),
        in_eval=True,
    ),
    _right(
        "평가 a05: 밝힌 기준과 같음 (사고가 난 때를 말했고 사고월)",
        _ACCIDENT_THEN_PAID,
        _ir("paid_amount_sum", "accident_month"),
        in_eval=True,
    ),
    _wrong(
        "평가 a05: 밝힌 기준과 다름 (사고가 난 때를 말했는데 지급월)",
        _ACCIDENT_THEN_PAID,
        _ir("paid_amount_sum", "payment_month"),
        in_eval=True,
    ),
    _PAID_BUT_ACCIDENT_MONTH,
    # ---- 평가에 없는 문장. 프롬프트를 고를 때는 이 결과를 먼저 본다.
    _right(
        "밝히지 않음, 청구 건수 11월 (a09와 같은 표현, 기본 기준인 사고월)",
        "2019년 11월 보험금 청구는 몇 건이야?",
        _ir("claim_count", period=("2019-11", "2019-11")),
    ),
    _right(
        "밝히지 않음, 청구 건수 10월 (기본 기준인 사고월)",
        "2018년 10월 청구 건수 알려줘",
        _ir("claim_count", period=("2018-10", "2018-10")),
    ),
    _right(
        "밝히지 않음, 청구 건수 분기 (기본 기준인 사고월)",
        "2020년 1분기 보험금 청구 건수는?",
        _ir("claim_count", period=("2020-01", "2020-03")),
    ),
    _right(
        "밝히지 않음, 지급액 (기본 기준인 지급월)",
        _NO_BASIS_PAID,
        _ir("paid_amount_sum", "payment_month", period=("2020-01", "2020-12")),
    ),
    _right(
        "밝힌 기준과 같음 (사고가 난 때를 말했고 사고월, 청구 건수)",
        "2018년 12월에 난 사고의 보험금 청구는 몇 건이야?",
        _ir("claim_count", period=("2018-12", "2018-12")),
    ),
    _right(
        "밝힌 기준과 같음 (지급된 때를 말했고 지급월)",
        _PAID_IN_HALF,
        _ir("paid_amount_sum", "payment_month", period=("2020-01", "2020-06")),
    ),
    _right(
        "밝힌 기준과 같음 (사고가 난 때를 말했고 사고월, 지급액의 기본 기준과 다름)",
        _ACCIDENT_IN_HALF,
        _ir("paid_amount_sum", "accident_month", period=("2018-07", "2018-12")),
    ),
    _wrong(
        "밝히지 않음, 기본 기준과 다름 (지급액인데 사고월)",
        _NO_BASIS_PAID,
        _ir("paid_amount_sum", "accident_month", period=("2020-01", "2020-12")),
        error=None,  # 근거 없는 기준이다. 오류 종류는 정하지 않는다
    ),
    _wrong(
        "밝힌 기준과 다름 (지급된 때를 말했는데 사고월)",
        _PAID_IN_HALF,
        _ir("paid_amount_sum", "accident_month", period=("2020-01", "2020-06")),
    ),
    _wrong(
        "밝힌 기준과 다름 (사고가 난 때를 말했는데 지급월)",
        _ACCIDENT_IN_HALF,
        _ir("paid_amount_sum", "payment_month", period=("2018-07", "2018-12")),
    ),
    _wrong(
        "밝힌 기준과 다름 (청구를 접수한 때를 말했는데 사고월)",
        "2018년 9월에 접수된 보험금 청구는 몇 건이야?",
        _ir("claim_count", period=("2018-09", "2018-09")),
    ),
    _wrong(
        "밝힌 기준과 다름 (청구한 때를 말했는데 사고월)",
        "2018년 10월에 청구한 건은 몇 건이야?",
        _ir("claim_count", period=("2018-10", "2018-10")),
    ),
)

CASE_SETS: dict[str, tuple[Case, ...]] = {
    "basic": CASES,
    "time_basis": TIME_BASIS_CASES,
    # 두 묶음에 같이 든 사례는 한 번만 넣는다
    "all": CASES + tuple(c for c in TIME_BASIS_CASES if c not in CASES),
}

MAX_RETRIES = 8  # 여러 개를 한 번에 부르면 분당 한도에 걸릴 수 있다. 걸리면 기다렸다가 다시 부른다


class RecordingClient:
    """Claude 클라이언트를 감싸서, 호출한 스레드마다 받은 응답을 차례로 모은다.

    Judge는 판정만 돌려주므로, 응답 원문과 토큰 수와 끝난 이유는 여기서 따로 받아 둔다.
    Judge는 형식이 어긋난 응답을 받으면 한 번 더 부른다 (claude.FORMAT_RETRIES). 그래서 판정
    하나에 응답이 둘일 수 있고, 마지막 응답만 남기면 앞 호출의 토큰이 빠진다.
    """

    def __init__(self, client: Any) -> None:
        self._client = client
        self._local = threading.local()
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> Any:
        message = self._client.messages.create(**request)
        if not hasattr(self._local, "messages"):
            self._local.messages = []
        self._local.messages.append(message)
        return message

    def take(self) -> list[Any]:
        """이 스레드에서 지난번 take() 뒤에 받은 응답을 받은 순서대로 꺼낸다."""
        messages = getattr(self._local, "messages", [])
        self._local.messages = []
        return messages


def _token_sum(messages: list[Any], name: str) -> int | None:
    counts = [getattr(getattr(m, "usage", None), name, None) for m in messages]
    counts = [c for c in counts if c is not None]
    return sum(counts) if counts else None


def _response_fields(messages: list[Any]) -> dict[str, Any]:
    """판정 하나를 얻느라 받은 응답들을 Outcome에 넣을 값으로 바꾼다.

    토큰 수는 모든 응답의 합이다 (걸린 시간도 모든 호출을 합친 값이다). 원문과 끝난 이유는
    판정을 정한 마지막 응답의 것이다.
    """
    if not messages:
        return {}
    last = messages[-1]
    texts = [b.text for b in getattr(last, "content", []) if getattr(b, "type", "") == "text"]
    return {
        "calls": len(messages),
        "input_tokens": _token_sum(messages, "input_tokens"),
        "output_tokens": _token_sum(messages, "output_tokens"),
        "stop_reason": getattr(last, "stop_reason", None),
        "raw": texts[0] if texts else None,
    }


def ask(judge: Judge, case: Case, recorder: RecordingClient | None = None) -> Outcome:
    """사례 하나를 Judge에 넣는다. 호출이 실패해도 멈추지 않고 실패로 적는다."""
    request = JudgeRequest(
        question=case.question, query_ir=case.query_ir, previous_ir=case.previous_ir
    )
    if recorder is not None:
        recorder.take()  # 앞 호출의 응답이 남아 있으면 버린다
    verdict, error = None, None
    started = time.perf_counter()
    try:
        verdict = judge(request)
    except Exception as failed:  # noqa: BLE001  한 번의 실패로 측정 전체를 잃지 않게 한다
        error = type(failed).__name__
    seconds = time.perf_counter() - started
    fields = _response_fields(recorder.take()) if recorder is not None else {}
    return Outcome(case, verdict, seconds, error=error, **fields)


def run(
    judge: Judge,
    cases: tuple[Case, ...] = CASES,
    repeats: int = 1,
    *,
    workers: int = 1,
    recorder: RecordingClient | None = None,
) -> list[Outcome]:
    """사례를 Judge에 넣고 판정과 걸린 시간을 모은다. repeats번 되풀이하고, workers개씩 부른다.

    결과의 순서는 넣은 순서와 같다 (1회차의 사례들, 2회차의 사례들, ...).
    """
    jobs = [case for _ in range(repeats) for case in cases]
    if workers <= 1:
        return [ask(judge, case, recorder) for case in jobs]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda case: ask(judge, case, recorder), jobs))


_TIME_BASIS: TimeBasis | None = None


def final_decision(o: Outcome) -> JudgeDecision:
    """그래프가 실제로 쓰는 결과. JudgeService처럼 코드 규칙을 적용한다 (#72, decision.py)."""
    global _TIME_BASIS
    if _TIME_BASIS is None:
        from semantic_layer.service import INSURANCE_CATALOG, load_catalog

        _TIME_BASIS = TimeBasis.from_catalog(load_catalog(INSURANCE_CATALOG))
    request = JudgeRequest(
        question=o.case.question, query_ir=o.case.query_ir, previous_ir=o.case.previous_ir
    )
    return apply_rules(decide(o.verdict), request, _TIME_BASIS)


def _expected(case: Case) -> str:
    return f"{case.expected} ({case.expected_error})" if case.expected_error else case.expected


def _actual(verdict: JudgeVerdict | None) -> str:
    if verdict is None:
        return "판정 실패"
    if verdict.error_types:
        return f"{verdict.verdict} ({', '.join(verdict.error_types)})"
    return verdict.verdict


def report(outcomes: list[Outcome]) -> str:
    """사례별 결과와 맨 아래 요약 한 줄."""
    lines: list[str] = []
    for number, o in enumerate(outcomes, start=1):
        if not o.verdict_ok:
            mark = "판정 불일치"
        elif o.error_ok is False:
            mark = "판정 일치, 오류 종류 다름"
        else:
            mark = "일치"
        decision = final_decision(o)
        code = decision.reason_code or decision.failure_code or decision.override
        lines += [
            f"[{number}/{len(outcomes)}] {o.case.name}: {mark}",
            f"  질문: {o.case.question}",
            f"  기대: {_expected(o.case)}",
            f"  판정: {_actual(o.verdict)} ({o.seconds:.1f}초)",
            f"  그래프 처리: {decision.action}" + (f" ({code})" if code else ""),
            f"  이유: {decision.message}",
        ]
        if decision.clarify_options:
            lines.append(f"  선택지: {' / '.join(decision.clarify_options)}")
        lines.append("")
    verdict_ok = sum(o.verdict_ok for o in outcomes)
    with_error = [o for o in outcomes if o.error_ok is not None]
    error_ok = sum(bool(o.error_ok) for o in with_error)
    lines.append(
        f"판정 일치 {verdict_ok}/{len(outcomes)}, 오류 종류 일치 {error_ok}/{len(with_error)}"
    )
    return "\n".join(lines)


def _counts(outcomes: list[Outcome], label: str) -> list[str]:
    """오탐과 미탐. 통과해야 하는 사례를 막았으면 오탐, 잡아야 하는 사례를 통과시켰으면 미탐이다.

    판정을 얻지 못한 것(판정 실패)은 둘 다 아니라서 따로 센다. 그래프에서는 보류가 된다.
    """

    def verdicts(expect_pass: bool) -> list[str | None]:
        chosen = [o for o in outcomes if (o.case.expected == "PASS") is expect_pass]
        return [o.verdict.verdict if o.verdict else None for o in chosen]

    should_pass, should_stop = verdicts(True), verdicts(False)
    false_alarms = sum(v not in ("PASS", None) for v in should_pass)
    misses = sum(v == "PASS" for v in should_stop)
    caught = len(should_stop) - misses - should_stop.count(None)
    lines = [
        f"{label}통과해야 하는 사례 {len(should_pass)}번: 통과 {should_pass.count('PASS')}, "
        f"잘못 막음(오탐) {false_alarms}, 판정 실패 {should_pass.count(None)}",
        f"{label}잡아야 하는 사례 {len(should_stop)}번: 잡음 {caught}, "
        f"놓침(미탐) {misses}, 판정 실패 {should_stop.count(None)}",
    ]
    # 그래프 처리 후: 코드 규칙(decision.apply_rules)을 적용한 뒤 (#72). 판정 실패는 ABSTAIN이 된다.
    final_pass = [final_decision(o).action for o in outcomes if o.case.expected == "PASS"]
    final_stop = [final_decision(o).action for o in outcomes if o.case.expected != "PASS"]
    lines += [
        f"{label}  그래프 처리 후 통과해야 하는 사례: 통과 {final_pass.count('PASS')}"
        f"/{len(final_pass)}",
        f"{label}  그래프 처리 후 잡아야 하는 사례: 놓침(미탐) {final_stop.count('PASS')}"
        f"/{len(final_stop)}",
    ]
    return lines


def _mean(values: list[float | int | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def tally(outcomes: list[Outcome]) -> str:
    """같은 사례를 여러 번 넣었을 때의 집계.

    사례별로 판정이 몇 번씩 나왔는지, 오탐과 미탐 수(평가에 없는 문장과 평가 질문과 같은 문장을
    나눠서), 판정을 얻지 못한 이유, 응답에서 맨 앞에 나온 항목, 평균 시간과 토큰 수.
    """
    cases: list[Case] = []  # 넣은 순서대로, 한 번씩
    for o in outcomes:
        if not any(o.case is seen for seen in cases):
            cases.append(o.case)
    lines: list[str] = []
    for number, case in enumerate(cases, start=1):
        mine = [o for o in outcomes if o.case is case]
        counts = Counter(_actual(o.verdict) for o in mine)
        seen = ", ".join(f"{name} {n}/{len(mine)}" for name, n in counts.most_common())
        finals = Counter(final_decision(o).action for o in mine)
        final = ", ".join(f"{name} {n}/{len(mine)}" for name, n in finals.most_common())
        lines += [f"[{number}/{len(cases)}] {case.name}", f"  질문: {case.question}"]
        lines += [f"  기대: {_expected(case)}", f"  판정: {seen}", f"  그래프 처리: {final}", ""]

    held_out = [o for o in outcomes if not o.case.in_eval]
    in_eval = [o for o in outcomes if o.case.in_eval]
    if held_out and in_eval:
        lines += _counts(held_out, "[평가에 없는 문장] ")
        lines += _counts(in_eval, "[평가 질문과 같은 문장] ")
        lines += _counts(outcomes, "[전체] ")
    else:
        lines += _counts(outcomes, "")
    failures = Counter(o.failure for o in outcomes if o.failure)
    if failures:
        lines.append("판정을 얻지 못한 이유: " + ", ".join(f"{k} {n}" for k, n in failures.items()))
    first = Counter(o.first_field for o in outcomes if o.first_field)
    if first:
        shown = ", ".join(f"{name} {n}/{sum(first.values())}" for name, n in first.most_common())
        lines.append(f"응답에서 맨 앞에 나온 항목: {shown}")
    seconds = _mean([o.seconds for o in outcomes])
    tokens_in, tokens_out = (
        _mean([o.input_tokens for o in outcomes]),
        _mean([o.output_tokens for o in outcomes]),
    )
    usage = f"평균 시간 {seconds:.2f}초"
    if tokens_in is not None and tokens_out is not None:
        usage += f", 평균 입력 토큰 {tokens_in:,.0f}, 평균 출력 토큰 {tokens_out:,.0f}"
    lines += [usage, f"판정 일치 {sum(o.verdict_ok for o in outcomes)}/{len(outcomes)}"]
    return "\n".join(lines)


def records(outcomes: list[Outcome], model: str) -> dict:
    """--out으로 남기는 내용. 가상 사례의 질문과 Judge의 응답뿐이다."""
    return {
        "model": model,
        "outcomes": [
            {
                "case": o.case.name,
                "question": o.case.question,
                "in_eval": o.case.in_eval,
                "expected": _expected(o.case),
                "verdict": o.verdict.verdict if o.verdict else None,
                "error_types": list(o.verdict.error_types) if o.verdict else [],
                "final_action": final_decision(o).action,
                "override": final_decision(o).override,
                "reason": o.verdict.reason if o.verdict else None,
                "failure": o.failure,
                "error": o.error,
                "seconds": round(o.seconds, 2),
                "calls": o.calls,
                "input_tokens": o.input_tokens,
                "output_tokens": o.output_tokens,
                "stop_reason": o.stop_reason,
                "first_field": o.first_field,
                "raw": o.raw,
            }
            for o in outcomes
        ],
    }


def _anthropic_client() -> Any:
    from anthropic import Anthropic

    return Anthropic(max_retries=MAX_RETRIES)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="가상 질문으로 실제 Claude Judge의 판정을 확인합니다."
    )
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--cases",
        choices=sorted(CASE_SETS),
        default="basic",
        help="넣을 사례 묶음 (기본 basic). time_basis는 기간 기준 사례다",
    )
    parser.add_argument("--repeats", type=int, default=1, help="사례마다 넣는 횟수 (기본 1)")
    parser.add_argument("--workers", type=int, default=1, help="한 번에 부르는 수 (기본 1)")
    parser.add_argument("--out", type=Path, help="판정 하나하나를 응답 원문과 함께 남길 JSON 파일")
    parser.add_argument(
        "--expect-first",
        metavar="NAME",
        help="본 실행 전에 한 번 불러서, 응답의 맨 앞 항목이 이 이름이 아니면 멈춘다",
    )
    args = parser.parse_args()
    if args.repeats < 1 or args.workers < 1:
        parser.error("--repeats와 --workers는 1 이상이어야 합니다")
    # 이 파일의 가상 사례만 보내므로 모의 데이터 전용 조건을 만족한다 (semantic_layer.smoke와 같음).
    recorder = RecordingClient(_anthropic_client())
    judge = claude_judge(args.model, mock_data_only=True, client=recorder)
    cases = CASE_SETS[args.cases]
    if args.expect_first is not None:
        probe = ask(judge, cases[0], recorder)
        print(f"응답 원문 (먼저 한 번): {probe.raw}")
        if probe.first_field != args.expect_first:
            print(
                f"멈춤: 응답의 맨 앞 항목이 {probe.first_field}입니다 ({args.expect_first} 기대)."
            )
            raise SystemExit(3)
    outcomes = run(judge, cases, args.repeats, workers=args.workers, recorder=recorder)
    print(report(outcomes) if args.repeats == 1 else tally(outcomes))
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(records(outcomes, args.model), ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
    if not all(o.verdict_ok for o in outcomes):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
