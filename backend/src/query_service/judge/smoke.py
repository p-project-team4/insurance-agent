"""실제 Claude로 Judge를 돌려 보는 smoke test.

가상 질문을 Judge에 넣고 판정을 기대값과 비교한다. 질문과 Query IR은 모두 이 파일에 적힌 가상
사례다. 실제 데이터는 쓰지 않는다.

- 기본 사례 8개 (CASES): 정상, 오류 5종, 모호한 질문, 후속 질문
- 기간 기준 사례 10개 (TIME_BASIS_CASES, #72): 맞는 해석 6개와 기준이 틀린 해석 4개.
  Judge가 맞는 해석을 막는 횟수(오탐)와 틀린 해석을 통과시키는 횟수(미탐)를 센다.

실행 (backend 가상환경에서):
    pip install -e "../semantic_layer[claude]"   # anthropic SDK
    export ANTHROPIC_API_KEY=...                  # 콘솔에서 발급한 키. 코드나 문서에 적지 않는다
    python -m query_service.judge.smoke --model claude-haiku-4-5
    python -m query_service.judge.smoke --model claude-haiku-4-5 --cases time_basis --repeats 20

Judge의 판정은 호출마다 달라질 수 있다. --repeats로 같은 사례를 여러 번 넣으면 사례별로 판정이
몇 번씩 나왔는지 센다. --out을 주면 판정 하나하나를 JSON 파일로 남긴다.

판정이 기대와 하나라도 다르면 종료 코드 1로 끝난다. 오류 종류만 다른 경우는 표시만 한다.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from insurance_common import Period, QueryIR

from query_service.judge.claude import Judge, claude_judge
from query_service.judge.decision import decide
from query_service.judge.models import JudgeRequest, JudgeVerdict


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    query_ir: QueryIR
    expected: str  # 기대하는 판정: PASS / RETRY / CLARIFY
    expected_error: str | None = None  # RETRY일 때 기대하는 오류 종류
    previous_ir: QueryIR | None = None  # 후속 질문일 때 이전 턴에서 답한 IR


@dataclass(frozen=True)
class Outcome:
    case: Case
    verdict: JudgeVerdict | None  # None은 판정 실패
    seconds: float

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

# 기간 기준 사례 (#72). 질문이 기간 기준을 밝혔는지, 밝혔다면 IR의 기준과 같은지를 본다.
# 앞의 여섯은 맞는 해석이라 통과해야 한다. 뒤의 넷은 질문이 밝힌 기준과 달라서 잡아야 한다.
# 청구 건수(claim_count)는 카탈로그에서 사고월만 기준으로 쓸 수 있다.
# 질문 문장은 Judge 프롬프트의 예시와 겹치지 않게 썼다. 예시를 외워서 맞히는지가 아니라
# 기준을 적용하는지를 보려는 것이다.
TIME_BASIS_CASES: tuple[Case, ...] = (
    Case(
        name="밝히지 않음, 청구 건수 9월 (기본 기준인 사고월)",
        question="2018년 9월 보험금 청구는 몇 건이야?",
        query_ir=_ir("claim_count", period=("2018-09", "2018-09")),
        expected="PASS",
    ),
    Case(
        name="밝히지 않음, 청구 건수 연도 (기본 기준인 사고월)",
        question="2019년 보험금 청구는 몇 건이야?",
        query_ir=_ir("claim_count"),
        expected="PASS",
    ),
    Case(
        name="밝히지 않음, 청구 건수 10월 (기본 기준인 사고월)",
        question="2018년 10월 청구 건수 알려줘",
        query_ir=_ir("claim_count", period=("2018-10", "2018-10")),
        expected="PASS",
    ),
    Case(
        name="밝히지 않음, 청구 건수 분기 (기본 기준인 사고월)",
        question="2020년 1분기 보험금 청구 건수는?",
        query_ir=_ir("claim_count", period=("2020-01", "2020-03")),
        expected="PASS",
    ),
    Case(
        name="밝히지 않음, 지급액 (기본 기준인 지급월)",
        question="2019년 보험금 지급액 합계는 얼마야?",
        query_ir=_ir("paid_amount_sum", "payment_month"),
        expected="PASS",
    ),
    Case(
        name="밝힌 기준과 같음 (사고가 난 때를 말했고 사고월)",
        question=_ACCIDENT_THEN_PAID,
        query_ir=_ir("paid_amount_sum", "accident_month"),
        expected="PASS",
    ),
    Case(
        name="밝힌 기준과 다름 (사고가 난 때를 말했는데 지급월)",
        question=_ACCIDENT_THEN_PAID,
        query_ir=_ir("paid_amount_sum", "payment_month"),
        expected="RETRY",
        expected_error="TIME_BASIS_CONFUSION",
    ),
    _PAID_BUT_ACCIDENT_MONTH,
    Case(
        name="밝힌 기준과 다름 (청구를 접수한 때를 말했는데 사고월)",
        question="2018년 9월에 접수된 보험금 청구는 몇 건이야?",
        query_ir=_ir("claim_count", period=("2018-09", "2018-09")),
        expected="RETRY",
        expected_error="TIME_BASIS_CONFUSION",
    ),
    Case(
        name="밝힌 기준과 다름 (청구한 때를 말했는데 사고월)",
        question="2018년 10월에 청구한 건은 몇 건이야?",
        query_ir=_ir("claim_count", period=("2018-10", "2018-10")),
        expected="RETRY",
        expected_error="TIME_BASIS_CONFUSION",
    ),
)

CASE_SETS: dict[str, tuple[Case, ...]] = {
    "basic": CASES,
    "time_basis": TIME_BASIS_CASES,
    # 두 묶음에 같이 든 사례는 한 번만 넣는다
    "all": CASES + tuple(c for c in TIME_BASIS_CASES if c not in CASES),
}


def run(judge: Judge, cases: tuple[Case, ...] = CASES, repeats: int = 1) -> list[Outcome]:
    """사례를 하나씩 Judge에 넣고 판정과 걸린 시간을 모은다. repeats번 되풀이한다."""
    outcomes = []
    for _ in range(repeats):
        for case in cases:
            request = JudgeRequest(
                question=case.question, query_ir=case.query_ir, previous_ir=case.previous_ir
            )
            started = time.perf_counter()
            verdict = judge(request)
            outcomes.append(Outcome(case, verdict, time.perf_counter() - started))
    return outcomes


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
        decision = decide(o.verdict)
        code = decision.reason_code or decision.failure_code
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


def tally(outcomes: list[Outcome]) -> str:
    """같은 사례를 여러 번 넣었을 때, 사례별로 판정이 몇 번씩 나왔는지와 오탐·미탐 수.

    - 오탐: 통과해야 하는 사례(기대 PASS)를 통과시키지 않았다 (RETRY나 CLARIFY).
    - 미탐: 잡아야 하는 사례(기대 RETRY, CLARIFY)를 통과시켰다 (PASS).
    - 판정 실패(응답이 잘렸거나 형식이 다름)는 둘 다 아니라서 따로 센다. 그래프에서는 보류가 된다.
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
        lines += [f"[{number}/{len(cases)}] {case.name}", f"  질문: {case.question}"]
        lines += [f"  기대: {_expected(case)}", f"  판정: {seen}", ""]

    def verdicts(expect_pass: bool) -> list[str | None]:
        chosen = [o for o in outcomes if (o.case.expected == "PASS") is expect_pass]
        return [o.verdict.verdict if o.verdict else None for o in chosen]

    should_pass, should_stop = verdicts(True), verdicts(False)
    false_alarms = sum(v not in ("PASS", None) for v in should_pass)
    misses = sum(v == "PASS" for v in should_stop)
    caught = len(should_stop) - misses - should_stop.count(None)
    matched = sum(o.verdict_ok for o in outcomes)
    lines += [
        f"통과해야 하는 사례 {len(should_pass)}번: 통과 {should_pass.count('PASS')}, "
        f"잘못 막음(오탐) {false_alarms}, 판정 실패 {should_pass.count(None)}",
        f"잡아야 하는 사례 {len(should_stop)}번: 잡음 {caught}, "
        f"놓침(미탐) {misses}, 판정 실패 {should_stop.count(None)}",
        f"판정 일치 {matched}/{len(outcomes)}",
    ]
    return "\n".join(lines)


def records(outcomes: list[Outcome], model: str) -> dict:
    """--out으로 남기는 내용. 가상 사례의 질문과 Judge의 판정뿐이다."""
    return {
        "model": model,
        "outcomes": [
            {
                "case": o.case.name,
                "question": o.case.question,
                "expected": _expected(o.case),
                "verdict": o.verdict.verdict if o.verdict else None,
                "error_types": list(o.verdict.error_types) if o.verdict else [],
                "reason": o.verdict.reason if o.verdict else None,
                "seconds": round(o.seconds, 2),
            }
            for o in outcomes
        ],
    }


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
    parser.add_argument("--out", type=Path, help="판정 하나하나를 남길 JSON 파일")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats는 1 이상이어야 합니다")
    # 이 파일의 가상 사례만 보내므로 모의 데이터 전용 조건을 만족한다 (semantic_layer.smoke와 같음).
    judge = claude_judge(args.model, mock_data_only=True)
    outcomes = run(judge, CASE_SETS[args.cases], args.repeats)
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
