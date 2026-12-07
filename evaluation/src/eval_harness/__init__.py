"""B0·B1·B2 비교 평가 하네스 (#28).

- models.py: 질문(Question), 실행 결과(Outcome), 시스템이 지킬 모양(System)
- scoring.py: 결과 값 비교와 판정 분류 (맞는 답 / 틀린 답 / 맞는 거절 / 불필요한 거절 / 오류)
- runner.py: 시스템마다 질문을 여러 번 실행
- metrics.py: 시스템별 지표 계산 (핵심 지표는 자신 있게 틀린 비율, 답한 비율과 같이 본다)
- report.py: 결과 표(마크다운)와 원자료(JSON)
- prepare_db.py: agent의 가상 사례로 평가용 DB 준비 (python -m eval_harness.prepare_db)
- gold.py: 질문 파일의 정답 SQL을 평가용 DB에서 돌려 정답 값과 비교 (python -m eval_harness.gold)
- systems.py: 백엔드를 System 모양으로 감싼다. Judge를 끄면 B1, 켜면 B2
- b0.py: B0. Claude가 테이블 정의만 보고 SQL을 직접 쓰고, 읽기 전용 실행기로 실행한다 (#27)
- cli.py: 평가 실행 명령 (python -m eval_harness.cli)
- injection.py: Judge 평가. 틀린 해석을 넣어서 Judge가 잡는지 본다
  (python -m eval_harness.injection)

채점과 집계는 backend와 agent를 불러오지 않는다. 비교할 시스템은 System 모양의 객체로 받는다.
prepare_db, gold, b0는 DB와 agent 패키지를, systems는 backend 패키지를 쓴다.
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
