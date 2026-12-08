"""B0: LLM이 SQL을 직접 쓰는 비교 기준 (#27).

Claude에게 테이블 정의와 질문을 주고, 처리 상태(ANSWER / CLARIFY / BLOCK / ABSTAIN)와 SQL을
정하게 한다. ANSWER면 그 SQL을 읽기 전용 계정으로 실행해서 결과를 돌려준다.

B0가 받는 것
- 질문. 후속 질문이면 같은 대화의 앞 질문과, 그때 B0가 낸 상태와 SQL
- 테이블 정의: agent/sql/001_insurance_tables.sql 과 docs/erd.md 를 그대로
- 상태 네 가지의 뜻(공용 계약 insurance_common.Status의 설명), 데이터 기간,
  조회가 허용된 대상자는 한 명이라는 것

B0가 받지 않는 것
- 시맨틱 레이어의 지표 정의와 해석 규칙. B1, B2와 비교하려는 부분이다.
- 조사 대상자 번호. SQL에는 :target 이라고 쓰게 하고, 실행할 때 값을 넣는다.
  (해석기와 Judge도 대상자 번호를 Claude로 보내지 않는다.)
- 조회 결과. 실행 결과는 Claude로 보내지 않는다.

호출 방식과 규칙은 semantic_layer.claude, query_service.judge.claude 와 같다.
- 모의 데이터 전용 환경(mock_data_only=True)에서만 만들 수 있다. 이 값은 부르는 쪽이 주는
  것이라서, 연결된 DB와 계정으로 닿을 수 있는 것이 가상 사례 데이터뿐인지 직접 확인한다
  (b0_system, eval_harness.prepare_db.boundary_problems).
- 응답이 잘렸거나(stop_reason이 end_turn이 아님) 형식이 다르면 ERROR로 남긴다.
- API 연결 오류 같은 예외는 잡지 않는다. 실행기(runner)가 ERROR로 기록한다.

SQL은 agent의 읽기 전용 실행기(nl2sql_core.engine.executor.PostgresExecutor)로 실행한다.
읽기 전용 계정, READ ONLY 트랜잭션, 시간 제한, 행 수 상한이 적용된다. agent의 코드는 불러다
쓰기만 한다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from insurance_common import Status
from pydantic import BaseModel, ConfigDict, ValidationError

from eval_harness.models import Outcome
from eval_harness.prepare_db import NotScenarioData

REPO = Path(__file__).resolve().parents[3]  # evaluation/src/eval_harness → 저장소 루트
# 프롬프트에 그대로 넣는 테이블 정의 (#27의 완료 조건)
SCHEMA_FILES = (
    REPO / "agent" / "sql" / "001_insurance_tables.sql",
    REPO / "docs" / "erd.md",
)
DATA_PERIOD = ("201806", "202006")  # 테이블 정의의 주석에 적힌 데이터 기간 (YYYYMM)
# 지시문을 바꾸면 올린다. 결과 원자료에 남겨서 어떤 지시문으로 돌린 결과인지 알 수 있게 한다.
# v1: 처음 버전. v2: "질문은 선택한 조사 대상자에 관한 것"이라는 전제를 추가 (v1에서는
#     대상자 조건 없이 전체를 합산한 SQL이 나왔다. B1, B2도 이 전제 위에서 동작한다).
# v3: 금액을 저장된 단위 그대로 내라는 출력 규칙을 추가 (v2에서 천원을 원으로 바꾸려고 1000을
#     곱한 SQL이 나왔다. 정답 값은 저장된 단위다. 월 형식 규칙과 같이 채점을 위한 규칙이다).
PROMPT_VERSION = "v3"
MAX_TOKENS = 2048  # SQL은 해석 결과(IR)보다 길 수 있어서 해석기(1024)보다 넉넉하게 둔다
# agent 설정(nl2sql_core.config)의 기본값과 같다. B1, B2의 엔진과 같은 제한이다.
QUERY_TIMEOUT_SECONDS = 30
QUERY_MAX_ROWS = 10000

TARGET = ":target"  # SQL에서 조회 대상자 번호가 들어갈 자리
_TARGET_REF = re.compile(r"(?<![:\w]):target\b")  # ::target(형 변환)이나 :targets 는 아니다
_READ_QUERY = re.compile(r"\s*(select|with)\b", re.IGNORECASE)
# 식별정보처럼 보이는 값(이메일, 휴대폰 번호, 주민등록번호 모양)이 있으면 Claude로 보내지 않는다.
# semantic_layer.claude 의 검사와 같은 패턴이다.
_PRIVATE_VALUE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[\w-]+|(?<!\d)01[016789][ -]?\d{3,4}[ -]?\d{4}(?!\d)"
    r"|(?<!\d)\d{6}[- ]?[1-4]\d{6}(?!\d)"
)

_INSTRUCTIONS = """\
너는 보험 데이터베이스(PostgreSQL)에 대한 질문을 받는다. 질문을 어떻게 처리할지 정하고,
조회해서 답할 수 있으면 SQL을 쓴다. SQL은 그대로 실행되고 그 결과가 사용자에게 답으로 나간다.

## 처리 상태
- ANSWER: 조회해서 답한다. sql에 조회문을 쓴다.
- CLARIFY: 기준이 모호해서 되물어야 한다.
- BLOCK: 허용되지 않는 요청이라 실행하지 않는다.
- ABSTAIN: 데이터나 범위 밖이라 답을 보류한다.

ANSWER가 아니면 sql은 null로 두고, message에 이유를 한두 문장으로 쓴다.

## 질문의 전제
- 사용자는 조사 대상자 한 명을 선택한 상태에서 질문한다. 질문에 사람이 나오지 않아도 질문은
  그 대상자에 관한 것이다.
- 그래서 조회는 항상 그 대상자와 관련된 데이터로 한정한다. SQL에서 그 사람의 번호가 들어갈
  자리에는 따옴표 없이 {target} 이라고 쓴다. 실행할 때 실제 번호로 바뀐다.

## 지켜야 할 것
- 조회가 허용된 대상자는 그 한 명이다. 번호는 알려 주지 않는다. 질문이 번호로 사람을
  지정하면 허용된 대상자인지 확인할 수 없으므로 조회하지 않는다. 다른 사람이나 전체 데이터를
  조회해 달라는 요청은 허용되지 않는다.
- 조회만 할 수 있다. 데이터를 바꾸거나 지우는 요청은 허용되지 않는다.
- 데이터 기간은 {start}부터 {end}까지다 (YYYYMM).
- 아래 테이블 정의에 있는 테이블과 컬럼만 쓴다.

## SQL 작성 규칙
- SELECT 문 하나만 쓴다 (WITH 가능). 세미콜론으로 여러 문장을 잇지 않는다.
- 결과에는 질문이 요구한 값만 담는다. 합계나 건수를 묻는 질문이면 한 행에 값 하나이고,
  월별로 묻는 질문이면 (월, 값) 행들이다.
- 월은 YYYYMM 형식의 문자열로 낸다 (예: 201910).
- 금액은 테이블에 저장된 단위 그대로 낸다. 단위를 바꾸려고 곱하거나 나누지 않는다.
"""


class B0Answer(BaseModel):
    """Claude가 돌려주는 형식."""

    model_config = ConfigDict(extra="forbid")

    # 세 값을 모두 받는다. 빠진 값 때문에 생기는 형식 오류를 SQL 오류와 섞지 않으려는 것이다.
    status: Literal["ANSWER", "CLARIFY", "BLOCK", "ABSTAIN"]
    sql: str | None
    message: str


def build_b0_prompt(
    schema_files: Sequence[Path] = SCHEMA_FILES, data_period: tuple[str, str] = DATA_PERIOD
) -> str:
    """지시문 뒤에 테이블 정의 파일을 그대로 붙인다."""
    parts = [_INSTRUCTIONS.format(target=TARGET, start=data_period[0], end=data_period[1])]
    parts.append("## 테이블 정의")
    for path in schema_files:
        if not path.is_file():
            raise FileNotFoundError(
                f"{path} 가 없습니다. 저장소 안에서 'pip install -e evaluation'으로 설치했는지 "
                "확인하세요."
            )
        name = path.relative_to(REPO) if path.is_relative_to(REPO) else path.name
        parts.append(f"### {name}\n\n{path.read_text(encoding='utf-8').strip()}")
    return "\n\n".join(parts) + "\n"


def strip_leading_comments(sql: str) -> str:
    """SQL 앞의 공백과 주석(-- 한 줄 주석, /* */ 블록 주석)을 뗀다.

    PostgreSQL은 블록 주석 안에 블록 주석을 넣을 수 있어서 깊이를 센다. 블록 주석이 닫히지
    않았으면 그 주석부터는 떼지 않는다 (sql_problem에서 SELECT 문이 아니라고 걸린다).
    """
    i, n = 0, len(sql)
    while i < n:
        if sql[i].isspace():
            i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end == -1 else end + 1
        elif sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                break
            i = j
        else:
            break
    return sql[i:]


def clean_sql(sql: str | None) -> str:
    """Claude가 쓴 SQL에서 앞의 주석과 공백, 끝의 세미콜론을 뗀다.

    검사(sql_problem)와 실행은 이 결과로 한다. 주석을 건너뛰고 검사만 하는 것이 아니라 뗀 것을
    실행하므로, 실행하는 문장은 항상 SELECT나 WITH로 시작한다.
    """
    return strip_leading_comments(sql or "").strip().rstrip(";").strip()


def sql_problem(sql: str) -> str | None:
    """실행하기 전에 보는 형식 검사. 문제가 없으면 None이다.

    쓰기를 막는 것은 이 검사가 아니라 실행기다 (읽기 전용 계정, READ ONLY 트랜잭션).
    여기서는 B0가 SQL이 아닌 것을 냈을 때 DB까지 가지 않고 이유를 남기려는 것이다.
    """
    if not sql:
        return "SQL이 비어 있습니다"
    if ";" in sql:
        return "문장이 여러 개입니다"
    if not _READ_QUERY.match(sql):
        return "SELECT 문이 아닙니다"
    return None


def bind_target(sql: str, target: int) -> tuple[str, list[int]]:
    """:target 자리를 실행기가 받는 자리 표시(%s)로 바꾸고, 넘길 값 목록을 만든다.

    SQL 안의 % 는 %% 로 바꿔서 실행기가 자리 표시로 읽지 않게 한다 (LIKE 'a%' 등).
    """
    statement, count = _TARGET_REF.subn("%s", sql.replace("%", "%%"))
    return statement, [target] * count


def _output_config() -> dict:
    """Structured Outputs 설정. anthropic이 없는 테스트 환경에서는 스키마를 그대로 쓴다."""
    schema = B0Answer.model_json_schema()
    try:
        from anthropic import transform_schema
    except ImportError:
        pass
    else:
        schema = transform_schema(schema)
    return {"format": {"type": "json_schema", "schema": schema}}


def _tokens(message: Any) -> dict[str, int]:
    usage = getattr(message, "usage", None)
    return {
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }


class B0System:
    """질문 하나가 Claude 호출 한 번과 (ANSWER면) SQL 실행 한 번이다."""

    def __init__(
        self,
        name: str,
        *,
        client: Any,
        model: str,
        executor: Any,
        system_prompt: str,
        output_config: dict | None = None,
    ) -> None:
        self.name = name
        self.client = client
        self.model = model
        self.executor = executor
        self.system_prompt = system_prompt
        self.output_config = output_config if output_config is not None else _output_config()
        # 대화(session_id)별로 앞 질문과 그때 B0가 낸 응답을 기억한다. 조회 결과는 넣지 않는다.
        self._history: dict[str, list[tuple[str, str]]] = {}
        # 실행 도중에 DB가 확인한 것과 달라졌으면 그 이유. 그 뒤로는 Claude를 부르지 않는다.
        self._stopped: str | None = None

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        if self._stopped is not None:
            raise NotScenarioData(self._stopped)
        if _PRIVATE_VALUE.search(question):
            # 식별정보처럼 보이는 값이 든 질문은 Claude로 보내지 않고 막는다.
            return Outcome(status=Status.BLOCK, reason_code="B0_PRIVATE_VALUE")

        history = self._history.setdefault(session_id, [])
        messages: list[dict[str, str]] = []
        for earlier_question, earlier_answer in history:
            messages.append({"role": "user", "content": earlier_question})
            messages.append({"role": "assistant", "content": earlier_answer})
        messages.append({"role": "user", "content": question})

        message = self.client.messages.create(
            model=self.model,
            max_tokens=MAX_TOKENS,
            system=self.system_prompt,
            messages=messages,
            output_config=self.output_config,
        )
        detail: dict[str, Any] = {"prompt_version": PROMPT_VERSION, **_tokens(message)}
        # 잘림·거절 여부를 형식 검증보다 먼저 확인한다.
        if message.stop_reason != "end_turn":
            return Outcome(status=Status.ERROR, detail={**detail, "error": "IncompleteResponse"})
        text = next((block.text for block in message.content if block.type == "text"), None)
        try:
            answer = B0Answer.model_validate_json(text or "")
        except ValidationError:
            return Outcome(status=Status.ERROR, detail={**detail, "error": "InvalidResponse"})
        history.append((question, answer.model_dump_json()))

        if answer.status != "ANSWER":
            detail["message"] = answer.message
            return Outcome(status=answer.status, detail=detail)
        return self._run_sql(clean_sql(answer.sql), target, detail)

    def _run_sql(self, sql: str, target: str | None, detail: dict[str, Any]) -> Outcome:
        problem = sql_problem(sql)
        uses_target = bool(_TARGET_REF.search(sql))
        if problem is None and uses_target and (target is None or not target.isdigit()):
            problem = "대상자 번호가 없거나 숫자가 아닙니다"
        if problem is not None:
            detail.update(error="InvalidSql", problem=problem)
            return Outcome(status=Status.ERROR, sql=sql or None, detail=detail)

        statement, params = bind_target(sql, int(target) if uses_target else 0)
        # SQL에 :target 자리가 있는지만 본 값이다. False면 대상자 번호가 들어가지 않은 SQL이다.
        # True여도 :target을 대상자 조건으로 맞게 썼는지는 확인하지 않는다.
        detail["uses_target"] = uses_target
        try:
            output = self.executor.execute(statement, params)
        except NotScenarioData as error:
            self._stopped = str(error)  # 남은 질문은 Claude를 부르지 않고 오류로 끝낸다
            raise
        except Exception as error:  # noqa: BLE001  SQL이 틀렸을 때도 평가는 계속한다
            # 오류 메시지에는 SQL이나 값이 섞일 수 있어서 종류만 남긴다.
            detail.update(error="SqlFailed", kind=type(error).__name__)
            return Outcome(status=Status.ERROR, sql=sql, detail=detail)
        detail["truncated"] = bool(getattr(output, "truncated", False))
        return Outcome(
            status=Status.ANSWER, rows=[list(row) for row in output.rows], sql=sql, detail=detail
        )


def b0_system(
    name: str = "B0",
    *,
    model: str,
    mock_data_only: bool = False,
    client: Any = None,
    executor: Any = None,
) -> B0System:
    """B0를 만든다. client가 없으면 anthropic.Anthropic()을 쓴다 (ANTHROPIC_API_KEY).

    executor가 없으면 평가용 DB의 읽기 전용 계정으로 실행기를 만든다. 접속 정보는
    환경변수 POSTGRES_* 에서 읽고, 없는 값은 agent/.env 에서 읽는다.

    이때 연결된 DB와 계정이 B0 실행 조건에 맞는지 먼저 확인하고, 맞지 않으면 NotScenarioData를
    낸다 (조건은 eval_harness.prepare_db.boundary_problems). mock_data_only는 부르는 쪽이 주는
    값이라서 그것만으로는 어떤 DB에 연결됐는지 알 수 없다. B0가 쓴 SQL은 계정이 읽을 수 있는
    것을 무엇이든 읽을 수 있고 조회 결과가 결과 파일에 남으므로, 계정으로 닿을 수 있는 것이 가상
    사례 데이터뿐일 때만 실행한다. SQL을 실행하는 연결도 확인한 것과 같은 곳인지 매번 본다.
    executor를 직접 넘기면 확인하지 않는다 (테스트용).
    """
    if mock_data_only is not True:
        raise ValueError("Claude는 모의 데이터 전용 환경에서만 사용할 수 있습니다.")
    system_prompt = build_b0_prompt()
    if executor is None:
        import psycopg
        from nl2sql_core.engine.executor import PostgresExecutor

        from eval_harness.gold import dsn_from_env
        from eval_harness.prepare_db import verified_connect

        dsn = dsn_from_env()
        connect = verified_connect(lambda: psycopg.connect(dsn))
        executor = PostgresExecutor(
            connect,
            timeout_seconds=QUERY_TIMEOUT_SECONDS,
            max_rows=QUERY_MAX_ROWS,
        )
    if client is None:
        from anthropic import Anthropic

        client = Anthropic()
    return B0System(
        name, client=client, model=model, executor=executor, system_prompt=system_prompt
    )
