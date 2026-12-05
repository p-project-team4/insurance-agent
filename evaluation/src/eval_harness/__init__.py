"""B0·B1·B2 비교 평가 하네스 (#28).

- models.py: 질문(Question), 실행 결과(Outcome), 시스템이 지킬 모양(System)
- scoring.py: 결과 값 비교와 판정 분류 (맞는 답 / 틀린 답 / 맞는 거절 / 불필요한 거절 / 오류)
- runner.py: 시스템마다 질문을 여러 번 실행
- metrics.py: 시스템별 지표 계산 (주 지표는 틀린 답 비율)
- report.py: 결과 표(마크다운)와 원자료(JSON)

이 패키지는 backend와 agent를 불러오지 않는다. 비교할 시스템은 System 모양의 객체로 받는다.
실제 시스템(B0, B1, B2)을 감싸는 코드와 평가 질문은 다음 PR에서 추가한다.
"""

from eval_harness.metrics import Metrics, summarize
from eval_harness.models import Outcome, Question, System, load_questions
from eval_harness.report import dump_json, to_markdown
from eval_harness.runner import RunResult, run
from eval_harness.scoring import Score, Verdict, classify, rows_match

__all__ = [
    "Metrics",
    "Outcome",
    "Question",
    "RunResult",
    "Score",
    "System",
    "Verdict",
    "classify",
    "dump_json",
    "load_questions",
    "rows_match",
    "run",
    "summarize",
    "to_markdown",
]
