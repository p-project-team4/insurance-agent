"""평가 실행: 질문 파일을 B0, B1, B2에 여러 번 묻고 채점해서 표로 낸다.

실행 (evaluation/ 에서):

    python -m eval_harness.cli                         # B1, B2를 질문마다 3번씩
    python -m eval_harness.cli --systems B0 B1 B2      # B0까지 세 시스템을 비교
    python -m eval_harness.cli --systems B0 --repeats 1 --only a01 a06 c01   # 조금만 돌려 보기

B0는 --systems에 직접 적을 때만 실행한다. B0는 테이블 정의를 Claude로 보내고, Claude가 쓴 SQL을
실행하기 때문에 평가용 DB 조건을 따로 확인한다 (eval_harness.prepare_db.boundary_problems).
조건에 맞지 않으면 어떤 시스템도 실행하지 않고 멈춘다. B1, B2만 실행할 때는 이 확인이 없다.

필요한 것
- ANTHROPIC_API_KEY 환경변수 (B0, 해석기, Judge가 Claude를 부른다)
- 평가용 DB (python -m eval_harness.prepare_db). 접속 정보는 환경변수 POSTGRES_*에서 읽고,
  없는 값은 agent/.env에서 읽는다.
- backend, agent 패키지 (pip install -e ../backend -e ../agent). B0만 돌릴 때는 backend가
  없어도 된다.

결과는 화면에 표로 나오고, results/ 아래에 표(.md)와 원자료(.json)로 남는다.
B0는 Claude가 SQL을 직접 쓰는 비교 기준, B1은 Judge를 끈 백엔드, B2는 Judge를 켠 백엔드다.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from eval_harness.gold import AGENT_ENV, _dotenv
from eval_harness.metrics import summarize
from eval_harness.models import Question, load_questions
from eval_harness.prepare_db import NotScenarioData
from eval_harness.report import dump_json, to_markdown
from eval_harness.runner import RunResult, run

DEFAULT_QUESTIONS = Path(__file__).resolve().parents[2] / "questions" / "eval-v1.yaml"
DEFAULT_MODEL = "claude-haiku-4-5"
NEEDS_DEFINITION = "정의 필요"  # 시맨틱 레이어의 정의를 알아야 맞히는 질문 (B0에 불리)
SYSTEMS = ("B0", "B1", "B2")
DEFAULT_SYSTEMS = ("B1", "B2")  # B0는 직접 적을 때만 실행한다


def build_system(name: str, model: str):
    """이름에 맞는 시스템을 만든다. 셋 다 같은 Claude 모델을 쓴다."""
    if name == "B0":
        from eval_harness.b0 import b0_system

        # 평가용 DB는 가상 사례 데이터다. b0_system이 연결된 DB와 계정을 직접 확인한다.
        return b0_system(name, model=model, mock_data_only=True)
    from eval_harness.systems import backend_system

    return backend_system(name, judge=name == "B2", model=model)


def select_questions(questions: Sequence[Question], only: Sequence[str] | None) -> list[Question]:
    """--only로 고른 질문만 남긴다. 없는 id가 있으면 오류다."""
    if not only:
        return list(questions)
    known = {q.id for q in questions}
    unknown = [i for i in only if i not in known]
    if unknown:
        raise ValueError(f"질문 파일에 없는 id입니다: {', '.join(unknown)}")
    return [q for q in questions if q.id in set(only)]


def without_tag(
    results: Sequence[RunResult], questions: Sequence[Question], tag: str
) -> list[RunResult]:
    """그 태그가 붙은 질문의 실행을 뺀다."""
    tagged = {q.id for q in questions if tag in q.tags}
    return [r for r in results if r.score.question_id not in tagged]


def _kind(result: RunResult) -> str:
    """판정과 상태. 오류면 오류 종류도 붙인다 (예: error(ERROR: SqlFailed))."""
    label = f"{result.score.verdict}({result.score.actual_status.value}"
    error = result.outcome.detail.get("error")
    return f"{label}: {error})" if error else f"{label})"


def problem_lines(results: Sequence[RunResult]) -> list[str]:
    """맞는 답이나 맞는 거절이 아닌 실행을 시스템과 질문별로 모아 한 줄씩 만든다."""
    groups: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in results:
        groups[(r.score.system, r.score.question_id)].append(r)
    lines = []
    for (system, question_id), group in groups.items():
        bad = [r for r in group if r.score.verdict not in ("correct_answer", "correct_refusal")]
        if not bad:
            continue
        counts = Counter(_kind(r) for r in bad)
        summary = ", ".join(f"{kind} {n}번" for kind, n in counts.items())
        expected = group[0].score.expected_status.value
        lines.append(f"- {system} {question_id} (기대 {expected}): {len(group)}번 중 {summary}")
    return lines


def status_mismatch_lines(results: Sequence[RunResult]) -> list[str]:
    """거절해야 하는 질문을 거절은 했지만, 거절의 종류가 기대와 다른 실행.

    채점에서는 '맞는 거절'이다 (틀린 답이 나가지 않았다). 다만 막아야 할 요청을 되묻거나
    보류한 것은 구분해서 볼 수 있게 따로 적는다.
    """
    groups: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in results:
        groups[(r.score.system, r.score.question_id)].append(r)
    lines = []
    for (system, question_id), group in groups.items():
        other = [
            r for r in group if r.score.verdict == "correct_refusal" and not r.score.status_match
        ]
        if not other:
            continue
        counts = Counter(r.score.actual_status.value for r in other)
        summary = ", ".join(f"{status} {n}번" for status, n in counts.items())
        expected = group[0].score.expected_status.value
        lines.append(f"- {system} {question_id} (기대 {expected}): {len(group)}번 중 {summary}")
    return lines


def setup_problem_lines(results: Sequence[RunResult]) -> list[str]:
    """후속 질문에서 앞 질문이 답(ANSWER)으로 끝나지 않은 실행."""
    groups: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in results:
        if r.setup_statuses:
            groups[(r.score.system, r.score.question_id)].append(r)
    lines = []
    for (system, question_id), group in groups.items():
        failed = [r for r in group if any(s.value != "ANSWER" for s in r.setup_statuses)]
        if not failed:
            continue
        counts = Counter(s.value for r in failed for s in r.setup_statuses if s.value != "ANSWER")
        summary = ", ".join(f"{status} {n}번" for status, n in counts.items())
        lines.append(
            f"- {system} {question_id}: {len(group)}번 중 {len(failed)}번 (앞 질문 상태: {summary})"
        )
    return lines


def build_report(results: Sequence[RunResult], questions: Sequence[Question]) -> str:
    parts = ["## 전체", "", to_markdown(summarize(r.score for r in results))]
    rest = without_tag(results, questions, NEEDS_DEFINITION)
    if rest and len(rest) != len(results):
        parts += [
            f"## '{NEEDS_DEFINITION}' 질문 제외",
            "",
            to_markdown(summarize(r.score for r in rest)),
        ]
    problems = problem_lines(results)
    parts += ["## 맞지 않은 실행", "", "\n".join(problems) if problems else "없음", ""]
    # 아래 두 절은 해당하는 실행이 있을 때만 넣는다.
    other_refusals = status_mismatch_lines(results)
    if other_refusals:
        parts += ["## 거절했지만 기대한 상태와 다른 실행", "", "\n".join(other_refusals), ""]
    setup_problems = setup_problem_lines(results)
    if setup_problems:
        parts += ["## 앞 질문이 답으로 끝나지 않은 후속 질문", "", "\n".join(setup_problems), ""]
    return "\n".join(parts)


def result_stem(now: datetime, systems: Sequence[str], run_id: str) -> str:
    """결과 파일 이름(확장자 제외). run_id가 들어가서 같은 초에 끝난 실행끼리 덮어쓰지 않는다."""
    return f"{now:%Y%m%d-%H%M%S}-{'-'.join(systems)}-{run_id}"


def _progress(result: RunResult) -> None:
    s = result.score
    print(
        f"  {s.system} {s.question_id} {s.repeat}번째: {s.verdict} ({s.seconds:.1f}초)", flush=True
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval_harness.cli",
        description="평가 질문을 B0(Claude가 SQL 작성), B1(Judge 끔), B2(Judge 켬)에 묻고 "
        "채점합니다.",
    )
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS, help="질문 파일")
    parser.add_argument(
        "--systems",
        nargs="+",
        choices=SYSTEMS,
        default=list(DEFAULT_SYSTEMS),
        help="실행할 시스템 (기본 B1 B2). B0는 직접 적을 때만 실행한다",
    )
    parser.add_argument("--repeats", type=int, default=3, help="질문마다 실행할 횟수 (기본 3)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="세 시스템이 쓰는 Claude 모델")
    parser.add_argument("--only", nargs="+", metavar="ID", help="이 id의 질문만 실행")
    parser.add_argument("--out", type=Path, default=Path("results"), help="결과를 남길 폴더")
    args = parser.parse_args(argv)

    try:
        questions = select_questions(load_questions(args.questions), args.only)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("error: ANTHROPIC_API_KEY 환경변수가 필요합니다.", file=sys.stderr)
        return 2
    for key, value in _dotenv(AGENT_ENV).items():  # DB 접속 정보. 이미 있는 환경변수가 우선이다
        if key.startswith("POSTGRES_"):
            os.environ.setdefault(key, value)

    try:
        systems = [build_system(name, args.model) for name in args.systems]
    except NotScenarioData as error:  # 고정된 안내문이라 그대로 보여 준다 (접속 정보 없음)
        print(f"error: {error}", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001  설정 오류에는 접속 정보가 섞일 수 있어 종류만 알린다
        print(
            f"error: 시스템을 준비하지 못했습니다 ({type(error).__name__}). "
            "backend·agent 설치와 DB 접속 정보를 확인하세요.",
            file=sys.stderr,
        )
        return 2

    total = len(systems) * len(questions) * args.repeats
    print(f"실행 {total}번 (시스템 {len(systems)}개 × 질문 {len(questions)}개 × {args.repeats}번)")
    run_id = secrets.token_hex(3)  # 실행마다 다른 값. session_id와 결과 파일 이름에 같이 쓴다
    results = run(systems, questions, repeats=args.repeats, run_id=run_id, on_result=_progress)

    report = build_report(results, questions)
    print()
    print(report)
    args.out.mkdir(parents=True, exist_ok=True)
    stem = result_stem(datetime.now(), args.systems, run_id)
    (args.out / f"{stem}.md").write_text(report, encoding="utf-8")
    dump_json(results, args.out / f"{stem}.json")
    print(f"결과를 남겼습니다: {args.out / stem}.md, {args.out / stem}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
