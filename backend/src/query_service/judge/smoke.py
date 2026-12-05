"""실제 Claude로 Judge를 돌려 보는 smoke test.

가상 질문 8개(정상, 오류 5종, 모호한 질문, 후속 질문)를 Judge에 넣고 판정을 기대값과 비교한다.
질문과 Query IR은 모두 이 파일에 적힌 가상 사례다. 실제 데이터는 쓰지 않는다.

실행 (backend 가상환경에서):
    pip install -e "../semantic_layer[claude]"   # anthropic SDK
    export ANTHROPIC_API_KEY=...                  # 콘솔에서 발급한 키. 코드나 문서에 적지 않는다
    python -m query_service.judge.smoke --model claude-haiku-4-5

판정이 기대와 하나라도 다르면 종료 코드 1로 끝난다. 오류 종류만 다른 경우는 표시만 한다.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass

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
) -> QueryIR:
    """2019년 한 해를 조회하는 가상 IR. 지표·기준·역할·나누는 기준만 사례마다 바꾼다."""
    return QueryIR(
        subject="A",
        role=role,
        metrics=[metric],
        period=Period(start="2019-01", end="2019-12", date_type=date_type),
        group_by=list(group_by),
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
    Case(
        name="기준 시점 혼동 (지급 기준을 물었는데 사고월)",
        question="A와 관련된 청구에서 2019년에 지급된 보험금 합계는 얼마야?",
        query_ir=_ir("paid_amount_sum", "accident_month"),
        expected="RETRY",
        expected_error="TIME_BASIS_CONFUSION",
    ),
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


def run(judge: Judge, cases: tuple[Case, ...] = CASES) -> list[Outcome]:
    """사례를 하나씩 Judge에 넣고 판정과 걸린 시간을 모은다."""
    outcomes = []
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


def main() -> None:
    parser = argparse.ArgumentParser(
        description="가상 질문으로 실제 Claude Judge의 판정을 확인합니다."
    )
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    # 이 파일의 가상 사례만 보내므로 모의 데이터 전용 조건을 만족한다 (semantic_layer.smoke와 같음).
    outcomes = run(claude_judge(args.model, mock_data_only=True))
    print(report(outcomes))
    if not all(o.verdict_ok for o in outcomes):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
