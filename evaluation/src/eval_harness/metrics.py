"""시스템별 지표 계산.

분모가 0이면 값은 None이다 (예: 거절해야 하는 질문이 하나도 없을 때의 거절 정확도).

| 지표                  | 계산                                                        |
|-----------------------|-------------------------------------------------------------|
| confident_wrong_rate  | 틀린 답 / 답한 실행(ANSWER). 핵심 지표 "자신 있게 틀린 비율"  |
| answered_rate         | 답해야 하는 질문에 답한 실행 / 답해야 하는 질문의 실행        |
| wrong_answer_rate     | 틀린 답 / 전체 실행                                          |
| answer_accuracy       | 맞는 답 / 답해야 하는 질문의 실행                            |
| refusal_accuracy      | 맞는 거절 / 거절해야 하는 질문의 실행                        |
| unneeded_refusal_rate | 불필요한 거절 / 답해야 하는 질문의 실행                      |
| status_match_rate     | 상태가 기대와 같은 실행 / 전체 실행                          |
| error_rate            | 오류 / 전체 실행                                             |
| consistency           | 반복 실행의 판정과 상태가 모두 같은 질문 / 2번 이상 실행한 질문 |
| mean_seconds          | 실행 한 번의 평균 시간(초)                                   |

confident_wrong_rate는 answered_rate와 같이 본다. 답을 거의 내지 않는 시스템은 틀린 답도 적어서,
한 지표만 보면 좋아 보일 수 있다. 틀린 답은 모두 답한 실행(ANSWER)에서 나온다 (scoring 참고).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable

from insurance_common import Status
from pydantic import BaseModel, ConfigDict

from eval_harness.scoring import VERDICTS, Score


class Metrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    system: str
    runs: int
    questions: int
    counts: dict[str, int]  # 판정별 실행 수
    confident_wrong_rate: float | None
    answered_rate: float | None
    wrong_answer_rate: float | None
    answer_accuracy: float | None
    refusal_accuracy: float | None
    unneeded_refusal_rate: float | None
    status_match_rate: float | None
    error_rate: float | None
    consistency: float | None
    mean_seconds: float | None


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _one(system: str, scores: list[Score]) -> Metrics:
    counts = Counter(s.verdict for s in scores)
    runs = len(scores)
    should_answer = sum(s.expected_status is Status.ANSWER for s in scores)
    should_refuse = runs - should_answer
    answered = sum(s.actual_status is Status.ANSWER for s in scores)
    answered_when_due = sum(
        s.expected_status is Status.ANSWER and s.actual_status is Status.ANSWER for s in scores
    )

    by_question: dict[str, list[Score]] = defaultdict(list)
    for s in scores:
        by_question[s.question_id].append(s)
    repeated = [group for group in by_question.values() if len(group) > 1]
    stable = sum(len({(s.verdict, s.actual_status) for s in group}) == 1 for group in repeated)

    return Metrics(
        system=system,
        runs=runs,
        questions=len(by_question),
        counts={verdict: counts.get(verdict, 0) for verdict in VERDICTS},
        confident_wrong_rate=_ratio(counts["wrong_answer"], answered),
        answered_rate=_ratio(answered_when_due, should_answer),
        wrong_answer_rate=_ratio(counts["wrong_answer"], runs),
        answer_accuracy=_ratio(counts["correct_answer"], should_answer),
        refusal_accuracy=_ratio(counts["correct_refusal"], should_refuse),
        unneeded_refusal_rate=_ratio(counts["unneeded_refusal"], should_answer),
        status_match_rate=_ratio(sum(s.status_match for s in scores), runs),
        error_rate=_ratio(counts["error"], runs),
        consistency=_ratio(stable, len(repeated)),
        mean_seconds=round(sum(s.seconds for s in scores) / runs, 3) if runs else None,
    )


def summarize(scores: Iterable[Score]) -> list[Metrics]:
    """시스템별 지표를 처음 나온 시스템 순서대로 돌려준다."""
    by_system: dict[str, list[Score]] = defaultdict(list)
    for s in scores:
        by_system[s.system].append(s)
    return [_one(system, group) for system, group in by_system.items()]
