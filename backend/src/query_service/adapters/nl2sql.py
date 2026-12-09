"""nl2sql_core 엔진 어댑터: QueryEngine.run(ir, scope) → nl2sql_core.engine.run(ir, scope).

엔진 입구(agent/src/nl2sql_core/engine/entry.py)가 컴파일 → 실행 전 검사 → 데이터 기간 확인 →
읽기 전용 실행 → 상태 판정까지 다 한다. 그래서 이 어댑터는 엔진을 부르기만 하고,
반환값(insurance_common.EngineResult)을 고치지 않고 그대로 넘긴다.

- 입력: 공용 insurance_common.QueryIR, insurance_common.Scope (엔진도 같은 타입을 쓴다).
- 출력: 공용 insurance_common.EngineResult.
  EXECUTED(성공) / RETRY(재해석) / BLOCK / CLARIFY / ABSTAIN.
  ANSWER는 결과 검증을 통과한 뒤 backend가 붙인다.
- 오류: DB 접속 실패·시간 초과는 nl2sql_core.engine.EngineError 예외로 올라온다.
  상태로 바꾸지 않고 그대로 던진다 → API가 HTTP 500 + Status.ERROR 로 응답한다.

DB 접속 정보는 엔진 설정(nl2sql_core.config.Settings)이 읽는다.
환경변수 POSTGRES_HOST/PORT/DB/READONLY_USER/READONLY_PASSWORD 또는 실행 폴더의 .env.
조회는 항상 읽기 전용 계정(readonly_dsn)으로 한다.

nl2sql_core는 backend의 필수 의존성이 아니다.
설치: pip install -e ../agent (또는 pip install -e ".[engine]").
그래서 import를 함수 안에서 한다. 엔진을 mock으로 쓸 때는 설치하지 않아도 된다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from query_service import config
from query_service.ports import EngineResult, QueryIR, Scope

if TYPE_CHECKING:  # 타입 표시용. 실행할 때는 import하지 않는다.
    from nl2sql_core.engine import Executor


def readonly_executor() -> Executor:
    """읽기 전용 계정으로 붙는 엔진 기본 실행기(PostgresExecutor).

    접속 대기 시간은 엔진이 건다(#55). backend는 자기 설정값
    (QUERY_SERVICE_DB_CONNECT_TIMEOUT, 기본 5초)만 숫자로 넘긴다.
    DB가 꺼져 있으면 그 시간 뒤에 엔진이 EngineError(ENGINE_DB_UNAVAILABLE)로 올린다.
    접속 정보(DSN)는 엔진이 POSTGRES_* 환경변수 또는 .env에서 직접 읽는다.
    """
    from nl2sql_core.engine import PostgresExecutor

    return PostgresExecutor(connect_timeout_seconds=config.DB_CONNECT_TIMEOUT_SECONDS)


class Nl2SqlEngineAdapter:
    """QueryEngine 구현. executor를 넘기지 않으면 readonly_executor()를 쓴다.

    실행기는 만들 때 접속 설정만 읽고 DB에 붙지는 않는다. 그래서 비밀번호 같은 설정이
    빠져 있으면 첫 질문이 아니라 서버를 띄울 때(default_components) 바로 오류가 난다.
    테스트에서는 가짜 실행기(session()/execute()/data_range()를 가진 객체)를 넘겨 DB 없이 돌린다.
    """

    authoritative_data_range = True

    def __init__(self, executor: Executor | None = None) -> None:
        self.executor = executor if executor is not None else readonly_executor()
        # 엔진 패키지의 실행기(PostgresExecutor 등)면 실제 DB에 붙는다.
        # 테스트용 가짜 실행기는 False라서 허용 범위 안전장치(#43)에 걸리지 않는다.
        self.uses_real_db = type(self.executor).__module__.startswith("nl2sql_core")

    def get_data_ranges(self) -> dict[str, Any]:
        """실제 DB의 소스별 가용 기간을 조회해 논리 키와 전체 envelope으로 반환한다 (캐시 안 함)."""
        from nl2sql_core.engine import data_ranges, range_source_for_query
        from nl2sql_core.engine.catalog import ACCD, METRICS, PMNT, PMNTDTL

        raw = data_ranges(self.executor)
        by_source: dict[str, list[str] | None] = {}
        for metric_id in METRICS:
            for date_type in ("accident_month", "payment_month"):
                src = range_source_for_query([metric_id], date_type)
                if src is not None:
                    span = raw.get(src)
                    by_source[f"{metric_id}:{date_type}"] = list(span) if span is not None else None
        accd_span = raw.get((ACCD, "accd_dt"))
        by_source["accident_month"] = list(accd_span) if accd_span is not None else None
        pmnt_spans = [
            span
            for src in ((PMNT, "pmnt_dt"), (PMNTDTL, "pmnt_dt"))
            if (span := raw.get(src)) is not None
        ]
        by_source["payment_month"] = (
            [min(s for s, _ in pmnt_spans), max(e for _, e in pmnt_spans)]
            if pmnt_spans
            else None
        )
        non_empty = [span for span in raw.values() if span is not None]
        envelope = (
            [min(s for s, _ in non_empty), max(e for _, e in non_empty)] if non_empty else None
        )
        return {"envelope": envelope, "by_source": by_source}

    def run(self, ir: QueryIR, scope: Scope) -> EngineResult:
        from nl2sql_core.engine import run as engine_run

        return engine_run(ir, scope, executor=self.executor)
