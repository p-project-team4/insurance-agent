"""Judge 평가: 해석기가 틀리게 해석한 상황을 일부러 만들어 Judge가 잡는지 본다 (오류 주입).

왜 필요한가
- 평가 질문 30개에서는 해석기가 틀린 해석을 내지 않아서 Judge가 잡을 것이 없었다 (B1과 B2의
  결과가 같았다). Judge는 틀린 해석을 잡는 장치라서, 틀린 해석이 있어야 효과를 잴 수 있다.

어떻게 하는가
- Claude 해석기 자리에 정해 둔 해석을 돌려주는 해석기(ScriptedInterpreter)를 넣는다.
  첫 해석은 틀린 해석을 돌려주고, 재해석 요청을 받으면 올바른 해석을 돌려준다.
- 그 뒤는 실제 시스템 그대로다: 시맨틱 레이어의 검사, (B2면) Judge, 엔진, 평가용 DB.
- B1(Judge 없음)은 틀린 해석 그대로 조회해서 틀린 답을 낸다. B2는 Judge가 잡으면 재해석해서
  맞는 답을 내고, 못 잡으면 B1과 같은 틀린 답을 낸다.

틀린 해석은 사람이 고르지 않고 규칙(OPERATORS)으로 만든다
- 올바른 해석(사람이 쓴 것, 파일의 intents)에서 한 군데만 바꾼다: 지표, 역할 조건, 기준 시점,
  집계 단위, 기간.
- 그중 (1) 시맨틱 레이어 검사를 통과하고 (2) 조회 결과가 정답과 달라지는 것만 사례로 쓴다.
  검사에 걸리는 해석은 실제로도 Judge까지 가지 않고, 결과가 같은 해석은 틀린 답이 아니다.
- 기간이 한 달인 질문에는 집계 단위(합계 ↔ 월별)를 바꾸지 않는다. 값이 같아서 틀린 답이 아니다.
- 질문 문장과 바꾼 내용이 같은 사례는 하나만 둔다. Judge에는 대상자 번호가 가지 않아서
  Judge가 보는 입력이 같기 때문이다.
- 올바른 해석 그대로인 사례(operator: none)도 같이 돌려서, Judge가 멀쩡한 해석을 틀렸다고
  하는 경우를 센다.

주의: 이 실험에서 B1의 틀린 답 비율은 만든 조건이다 (전부 틀린 해석을 넣었으므로). 봐야 할 값은
B2가 그중 얼마를 막았는지와, 올바른 해석을 얼마나 그대로 통과시켰는지다.

실행 (evaluation/ 에서):

    python -m eval_harness.injection --repeats 1     # B1, B2에 사례마다 한 번씩
    python -m eval_harness.injection --generate      # 사례 파일을 다시 만든다 (Claude 호출 없음)
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from insurance_common import Status
from pydantic import BaseModel, ConfigDict, Field

from eval_harness.models import Outcome, Question, load_questions
from eval_harness.report import dump_json
from eval_harness.runner import RunResult, question_id_of, run

HERE = Path(__file__).resolve().parents[2]
DEFAULT_QUESTIONS = HERE / "questions" / "eval-v1.yaml"
DEFAULT_CASES = HERE / "questions" / "judge-injection-v1.yaml"
DEFAULT_MODEL = "claude-haiku-4-5"
NONE = "none"  # 올바른 해석 그대로 (대조)

Intent = dict[str, Any]  # semantic_layer의 InterpretedIntent에 넣을 값 (status 제외)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Case(_Model):
    """사례 하나: 어느 질문에 어떤 틀린 해석을 넣는지."""

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    question: str  # 질문 파일(eval-v1.yaml)의 질문 id
    operator: str  # OPERATORS의 이름. none이면 올바른 해석 그대로
    wrong: Intent | None = None


class InjectionFile(_Model):
    intents: dict[str, Intent]  # 질문 id → 사람이 쓴 올바른 해석
    cases: list[Case] = Field(default_factory=list)


def load_cases(path: Path = DEFAULT_CASES) -> InjectionFile:
    return InjectionFile.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


# ---------------------------------------------------------------- 틀린 해석을 만드는 규칙


def _metric(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """지표 혼동: 사고 건수와 청구 건수를 바꾼다."""
    swap = {"accident_count": "claim_count", "claim_count": "accident_count"}
    metrics = intent.get("metrics") or []
    if len(metrics) == 1 and metrics[0] in swap:
        yield "", {**intent, "metrics": [swap[metrics[0]]]}


def _role_added(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """조건 추가: 질문에 없는 역할 조건을 넣는다."""
    if intent.get("role") is None:
        yield "insured", {**intent, "role": "insured"}
        yield "victim", {**intent, "role": "victim"}


def _role_removed(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """조건 누락: 질문이 요구한 역할 조건을 뺀다."""
    if intent.get("role") is not None:
        yield "", {**intent, "role": None}


def _role_swapped(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """역할 뒤바뀜: 피보험자와 피해자를 바꾼다."""
    swap = {"insured": "victim", "victim": "insured"}
    if intent.get("role") in swap:
        yield "", {**intent, "role": swap[intent["role"]]}


def _time_basis(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """기준 시점 혼동: 지급월 기준과 사고월 기준을 바꾼다 (두 기준을 다 쓸 수 있는 지급액만)."""
    swap = {"payment_month": "accident_month", "accident_month": "payment_month"}
    basis = intent.get("time_dimension")
    if intent.get("metrics") == ["paid_amount_sum"] and basis in swap:
        group_by = [swap[basis]] if intent.get("group_by") else []
        yield "", {**intent, "time_dimension": swap[basis], "group_by": group_by}


def _grouping(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """집계 단위 오류: 합계를 물었는데 월별로, 월별로 물었는데 합계로 낸다.

    기간이 한 달인 질문에는 적용하지 않는다. 한 달이면 합계와 월별의 값이 같고 월 표시만
    붙거나 빠져서, 채점에서는 표 모양이 달라 틀린 답으로 나오지만 실제로 틀린 답이 아니다.
    """
    if (intent.get("time_expression") or {}).get("kind") == "month":
        return
    if intent.get("group_by"):
        yield "", {**intent, "group_by": []}
    elif intent.get("time_dimension"):
        yield "", {**intent, "group_by": [intent["time_dimension"]]}


def _shift(month: str, by: int) -> str:
    year, number = int(month[:4]), int(month[5:7])
    index = year * 12 + (number - 1) + by
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _period(intent: Intent) -> Iterator[tuple[str, Intent]]:
    """기간 오류: 한 해는 6개월 앞당기고, 한 달은 다음 달로, 범위는 끝을 6개월 줄인다."""
    time = intent.get("time_expression") or {}
    if time.get("kind") == "year":
        wrong = {"kind": "range", "start": f"{time['year'] - 1}-07", "end": f"{time['year']}-06"}
    elif time.get("kind") == "month":
        wrong = {"kind": "month", "month": _shift(time["month"], 1)}
    elif time.get("kind") == "range":
        wrong = {"kind": "range", "start": time["start"], "end": _shift(time["end"], -6)}
    else:
        return
    yield "", {**intent, "time_expression": wrong}


# 이름 → (표에 쓸 설명, 규칙). 이름은 사례의 operator와 질문의 태그로 쓴다.
OPERATORS: dict[str, tuple[str, Callable[[Intent], Iterator[tuple[str, Intent]]]]] = {
    "metric": ("지표 혼동 (사고 건수 ↔ 청구 건수)", _metric),
    "role_added": ("조건 추가 (질문에 없는 역할)", _role_added),
    "role_removed": ("조건 누락 (질문이 요구한 역할)", _role_removed),
    "role_swapped": ("역할 뒤바뀜 (피보험자 ↔ 피해자)", _role_swapped),
    "time_basis": ("기준 시점 혼동 (지급월 ↔ 사고월)", _time_basis),
    "grouping": ("집계 단위 오류 (합계 ↔ 월별)", _grouping),
    "period": ("기간 오류", _period),
}
LABELS = {name: label for name, (label, _) in OPERATORS.items()} | {NONE: "올바른 해석 (대조)"}


def candidates(intents: dict[str, Intent]) -> list[Case]:
    """올바른 해석마다 규칙을 모두 적용해 만든 후보. 아직 거르지 않은 것이다."""
    cases = []
    for question_id, intent in intents.items():
        for name, (_, operator) in OPERATORS.items():
            for suffix, wrong in operator(intent):
                case_id = "-".join(part for part in (question_id, name, suffix) if part)
                cases.append(Case(id=case_id, question=question_id, operator=name, wrong=wrong))
    return cases


def case_questions(cases: Sequence[Case], questions: dict[str, Question]) -> list[Question]:
    """사례를 채점할 수 있는 질문 모양으로 바꾼다. 정답은 원래 질문의 정답이다."""
    result = []
    for case in cases:
        base = questions[case.question]
        if base.expected_status is not Status.ANSWER:
            raise ValueError(f"{case.id}: 답해야 하는 질문에만 해석을 넣을 수 있습니다.")
        result.append(
            base.model_copy(update={"id": case.id, "tags": [case.operator], "gold_sql": None})
        )
    return result


# ---------------------------------------------------------------- 정해 둔 해석을 돌려주는 해석기


class ScriptedInterpreter:
    """Claude 해석기 자리에 들어간다. Claude를 부르지 않고 정해 둔 해석을 돌려준다.

    active가 (질문 문장, 틀린 해석)이면 그 질문의 첫 해석으로 틀린 해석을 돌려준다.
    재해석 요청(feedback이 있음)이거나 다른 질문(후속 질문의 앞 질문 등)이면 올바른 해석이다.
    """

    def __init__(self, correct: dict[str, Intent]) -> None:
        self.correct = correct  # 질문 문장 → 올바른 해석
        self.active: tuple[str, Intent] | None = None
        self.served: list[str] = []  # 이번 질문에서 돌려준 해석의 종류 (wrong / correct)

    def __call__(self, prompt: str, request_json: str):
        from semantic_layer.intent import InterpretedIntent

        request = json.loads(request_json)
        question, feedback = request["question"], request.get("feedback") or []
        if self.active is not None and question == self.active[0] and not feedback:
            self.served.append("wrong")
            return InterpretedIntent(status="RESOLVED", **self.active[1])
        self.served.append("correct")
        return InterpretedIntent(status="RESOLVED", **self.correct[question])


class InjectedSystem:
    """백엔드에 사례별로 틀린 해석을 끼워 넣는 System."""

    def __init__(
        self,
        backend: Any,
        script: ScriptedInterpreter,
        cases: Sequence[Case],
        questions: dict[str, Question],
    ) -> None:
        self.name = backend.name
        self.backend = backend
        self.script = script
        self.cases = {case.id: case for case in cases}
        self.questions = questions

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        case = self.cases[question_id_of(session_id)]
        base = self.questions[case.question]
        # 틀린 해석은 그 사례의 본 질문에만 넣는다. 후속 질문의 앞 질문은 올바르게 해석한다.
        inject = case.wrong is not None and question == base.question
        self.script.active = (base.question, case.wrong) if inject else None
        self.script.served = []
        outcome = self.backend.ask(session_id, question, target)
        detail = {**outcome.detail, "operator": case.operator, "served": list(self.script.served)}
        return outcome.model_copy(update={"detail": detail})


def injected_system(
    name: str,
    *,
    judge: Any | None,
    file: InjectionFile,
    questions: dict[str, Question],
    cases: Sequence[Case] | None = None,
) -> InjectedSystem:
    """해석기만 ScriptedInterpreter로 바꾼 백엔드. 시맨틱 레이어 검사, Judge, 엔진은 실제 것이다.

    judge는 백엔드의 JudgeService다 (claude_judge_service 참고). None이면 Judge 없이 조립한다.
    """
    from query_service.adapters.nl2sql import Nl2SqlEngineAdapter
    from query_service.adapters.semantic import SemanticLayerInterpreter
    from query_service.mocks import mock_components
    from query_service.service import QueryService

    from eval_harness.systems import BackendSystem, _environment

    correct = {questions[qid].question: intent for qid, intent in file.intents.items()}
    script = ScriptedInterpreter(correct)
    components = mock_components()
    components.interpreter = SemanticLayerInterpreter(script)
    components.engine = Nl2SqlEngineAdapter()
    if judge is not None:
        components.judge = judge
    # 실제 엔진에 요청의 target을 그대로 허용하는 범위(MockTargetScope)를 붙인 조립이라, 백엔드의
    # 안전장치(#43)가 QueryService를 만들 때 막는다. 평가용 DB는 가상 사례 데이터이므로
    # B1, B2(systems.py)와 같이 모의 DB 확인용이라고 밝힌다. 값은 만드는 동안만 걸어 둔다.
    with _environment({"QUERY_SERVICE_ALLOW_MOCK_SCOPE": "true"}):
        service = QueryService(components)
    backend = BackendSystem(name, service)
    return InjectedSystem(backend, script, file.cases if cases is None else cases, questions)


def claude_judge_service(model: str) -> Any:
    """실제 Claude Judge (ANTHROPIC_API_KEY 필요). 평가용 DB는 가상 사례 데이터다.

    Judge에는 질문과 해석만 가고 대상자 번호는 가지 않는다.
    """
    from query_service.judge import JudgeService, claude_judge

    return JudgeService(claude_judge(model, mock_data_only=True))


# ---------------------------------------------------------------- 사례 만들기


def generate(intents: dict[str, Intent], questions: dict[str, Question]) -> list[Case]:
    """후보를 Judge 없는 백엔드에 넣어 보고, 틀린 답이 나오는 것만 남긴다 (Claude 호출 없음).

    - 시맨틱 레이어 검사에 걸리거나 답이 정답과 같은 후보는 뺀다.
    - 질문 문장과 틀린 해석이 같은 후보는 처음 것만 남긴다.
    - 대조 사례(올바른 해석 그대로)는 질문 문장마다 하나씩 넣고, 맞는 답이 나오는지 확인한다.
    """
    controls, seen_text = [], set()
    for question_id in intents:
        text = questions[question_id].question
        if text not in seen_text:
            seen_text.add(text)
            controls.append(Case(id=f"{question_id}-{NONE}", question=question_id, operator=NONE))
    pool = controls + candidates(intents)
    file = InjectionFile(intents=intents, cases=pool)
    system = injected_system("B1", judge=None, file=file, questions=questions)
    results = run([system], case_questions(pool, questions), repeats=1, run_id="gen")
    verdicts = {r.score.question_id: r.score.verdict for r in results}

    bad_controls = [c.id for c in controls if verdicts[c.id] != "correct_answer"]
    if bad_controls:
        raise ValueError(f"올바른 해석인데 맞는 답이 나오지 않습니다: {', '.join(bad_controls)}")
    kept, seen = list(controls), set()
    for case in pool[len(controls) :]:
        key = (questions[case.question].question, json.dumps(case.wrong, sort_keys=True))
        if verdicts[case.id] == "wrong_answer" and key not in seen:
            seen.add(key)
            kept.append(case)
    return kept


_FILE_HEADER = """\
# Judge 평가용 사례 (오류 주입). 설명은 src/eval_harness/injection.py 맨 위에 있다.
#
# intents: 답해야 하는 질문의 올바른 해석. 사람이 썼다 (해석기가 내야 하는 값).
# cases:   규칙으로 만든 사례. 손으로 고치지 않는다. intents를 고쳤으면 다시 만든다:
#              python -m eval_harness.injection --generate
#          operator가 none이면 올바른 해석 그대로다 (대조). 나머지는 wrong이 넣을 틀린 해석이다.
"""


def dump_cases(file: InjectionFile, path: Path) -> None:
    body = yaml.safe_dump(
        file.model_dump(exclude_none=True), allow_unicode=True, sort_keys=False, width=100
    )
    Path(path).write_text(_FILE_HEADER + body, encoding="utf-8")


# ---------------------------------------------------------------- 결과 표


def first_judge_action(result: RunResult) -> str:
    """그 실행에서 Judge가 처음 내린 판정. Judge를 거치지 않았으면 '-'."""
    judged = result.outcome.detail.get("judge") or []
    return judged[0].get("action") or "-" if judged else "-"


def injection_report(results: Sequence[RunResult]) -> str:
    """시스템과 넣은 오류별로 결과를 센다."""
    groups: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in results:
        groups[(r.score.system, r.outcome.detail.get("operator", "?"))].append(r)
    systems = list(dict.fromkeys(r.score.system for r in results))
    operators = [name for name in LABELS if any((s, name) in groups for s in systems)]

    lines = ["## 넣은 오류별 결과", ""]
    lines.append("| 시스템 | 넣은 오류 | 실행 수 | 틀린 답 | 맞는 답 | 되물음·보류 | 오류 |")
    lines.append("|---|---|---|---|---|---|---|")
    for system in systems:
        for name in operators:
            group = groups.get((system, name))
            if not group:
                continue
            count = Counter(r.score.verdict for r in group)
            lines.append(
                f"| {system} | {LABELS[name]} | {len(group)} | {count['wrong_answer']} | "
                f"{count['correct_answer']} | {count['unneeded_refusal']} | {count['error']} |"
            )

    lines += ["", "## 요약", ""]
    for system in systems:
        injected = [r for (s, name), g in groups.items() if s == system and name != NONE for r in g]
        control = groups.get((system, NONE), [])
        if injected:
            wrong = sum(r.score.verdict == "wrong_answer" for r in injected)
            lines.append(
                f"- {system}: 틀린 해석을 넣은 실행 {len(injected)}번 중 틀린 답 {wrong}번, "
                f"막은 것 {len(injected) - wrong}번"
            )
            actions = Counter(first_judge_action(r) for r in injected)
            if set(actions) != {"-"}:
                shown = ", ".join(f"{action} {n}번" for action, n in sorted(actions.items()))
                lines.append(f"  - Judge의 첫 판정: {shown}")
        if control:
            right = sum(r.score.verdict == "correct_answer" for r in control)
            lines.append(f"- {system}: 올바른 해석 {len(control)}번 중 맞는 답 {right}번")
            actions = Counter(first_judge_action(r) for r in control)
            if set(actions) != {"-"}:
                # PASS가 아닌 판정은 멀쩡한 해석을 틀렸다고 한 것이다.
                # 재해석에서 같은 해석이 다시 나와 통과하면 답은 맞게 나간다.
                shown = ", ".join(f"{action} {n}번" for action, n in sorted(actions.items()))
                lines.append(f"  - Judge의 첫 판정: {shown}")

    missed = [
        r
        for r in results
        if r.outcome.detail.get("operator") != NONE and r.score.verdict == "wrong_answer"
    ]
    lines += ["", "## Judge가 있는데 틀린 답이 나간 사례", ""]
    with_judge = Counter(r.score.question_id for r in missed if first_judge_action(r) != "-")
    lines += [f"- {case_id}: {n}번" for case_id, n in with_judge.items()] or ["없음"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 실행 명령


def _progress(result: RunResult) -> None:
    s = result.score
    print(
        f"  {s.system} {s.question_id} {s.repeat}번째: {s.verdict} "
        f"(Judge 첫 판정 {first_judge_action(result)}, {s.seconds:.1f}초)",
        flush=True,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval_harness.injection",
        description="틀린 해석을 넣은 사례를 B1(Judge 끔), B2(Judge 켬)에 돌려 "
        "Judge가 잡는지 봅니다.",
    )
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="사례 파일")
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS, help="질문 파일")
    parser.add_argument("--systems", nargs="+", choices=("B1", "B2"), default=["B1", "B2"])
    parser.add_argument("--repeats", type=int, default=3, help="사례마다 실행할 횟수 (기본 3)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Judge의 Claude 모델")
    parser.add_argument("--only", nargs="+", metavar="ID", help="이 id의 사례만 실행")
    parser.add_argument("--out", type=Path, default=Path("results"), help="결과를 남길 폴더")
    parser.add_argument(
        "--generate", action="store_true", help="사례 파일의 cases를 다시 만든다 (Claude 호출 없음)"
    )
    args = parser.parse_args(argv)

    from eval_harness.gold import AGENT_ENV, _dotenv

    for key, value in _dotenv(AGENT_ENV).items():  # DB 접속 정보. 이미 있는 환경변수가 우선이다
        if key.startswith("POSTGRES_"):
            os.environ.setdefault(key, value)
    questions = {q.id: q for q in load_questions(args.questions)}
    file = load_cases(args.cases)

    if args.generate:
        cases = generate(file.intents, questions)
        dump_cases(InjectionFile(intents=file.intents, cases=cases), args.cases)
        count = Counter(case.operator for case in cases)
        print(f"사례 {len(cases)}개를 {args.cases}에 썼습니다.")
        for name, n in count.items():
            print(f"  {LABELS[name]}: {n}")
        return 0

    cases = file.cases
    if args.only:
        unknown = sorted(set(args.only) - {case.id for case in cases})
        if unknown:
            print(f"error: 사례 파일에 없는 id입니다: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [case for case in cases if case.id in set(args.only)]
    if "B2" in args.systems and not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "error: B2(Judge)를 돌리려면 ANTHROPIC_API_KEY 환경변수가 필요합니다.", file=sys.stderr
        )
        return 2
    try:
        systems = [
            injected_system(
                name,
                judge=claude_judge_service(args.model) if name == "B2" else None,
                file=file,
                questions=questions,
            )
            for name in args.systems
        ]
    except Exception as error:  # noqa: BLE001  설정 오류에는 접속 정보가 섞일 수 있어 종류만 알린다
        print(
            f"error: 시스템을 준비하지 못했습니다 ({type(error).__name__}). "
            "backend·agent 설치와 DB 접속 정보를 확인하세요.",
            file=sys.stderr,
        )
        return 2

    total = len(systems) * len(cases) * args.repeats
    print(f"실행 {total}번 (시스템 {len(systems)}개 × 사례 {len(cases)}개 × {args.repeats}번)")
    run_id = secrets.token_hex(3)
    results = run(
        systems,
        case_questions(cases, questions),
        repeats=args.repeats,
        run_id=run_id,
        on_result=_progress,
    )

    report = injection_report(results)
    print()
    print(report)
    args.out.mkdir(parents=True, exist_ok=True)
    stem = f"{datetime.now():%Y%m%d-%H%M%S}-injection-{'-'.join(args.systems)}-{run_id}"
    (args.out / f"{stem}.md").write_text(report, encoding="utf-8")
    dump_json(results, args.out / f"{stem}.json")
    print(f"결과를 남겼습니다: {args.out / stem}.md, {args.out / stem}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
