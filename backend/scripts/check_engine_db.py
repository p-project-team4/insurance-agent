"""고정 Query IR로 Backend → Engine → DB 연결을 확인하는 스크립트 (읽기 전용 조회 1번).

질문 해석(LLM) 없이, 정해 둔 IR 하나를 Nl2SqlEngineAdapter에 넣어 실제 PostgreSQL에서 실행한다.
DB 접속 정보는 엔진 설정이 읽는다: POSTGRES_HOST/PORT/DB/READONLY_USER/READONLY_PASSWORD
(환경변수 또는 이 스크립트를 실행하는 폴더의 .env). 관리자 계정은 쓰지 않는다.

사용 (backend/ 에서):
    python scripts/check_engine_db.py --join-sn 9000101
    python scripts/check_engine_db.py --join-sn 9000101 --metric paid_amount_sum \
        --start 2019-01 --end 2019-12 --date-type payment_month

출력: 엔진 상태(EXECUTED/BLOCK/CLARIFY/RETRY/ABSTAIN), 사유 코드, SQL, 결과 표, 실행 시간.
DB에 못 붙으면 EngineError(ENGINE_DB_UNAVAILABLE 등)를 보여 주고 종료 코드 1로 끝난다.
"""

from __future__ import annotations

import argparse
import sys

from nl2sql_core.engine import EngineError

from query_service.adapters.nl2sql import Nl2SqlEngineAdapter
from query_service.ports import QueryIR, Scope


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--join-sn", type=int, required=True, help="조회할 가명 차주번호 (DB에 있는 값)")
    p.add_argument("--metric", default="claim_count", help="엔진 카탈로그 지표 ID")
    p.add_argument("--start", default="2018-06", help="기간 시작 YYYY-MM")
    p.add_argument("--end", default="2020-06", help="기간 끝 YYYY-MM")
    p.add_argument(
        "--date-type", default="accident_month", choices=["accident_month", "payment_month"]
    )
    a = p.parse_args(argv)

    ir = QueryIR(
        subject=str(a.join_sn),
        metrics=[a.metric],
        period={"start": a.start, "end": a.end, "date_type": a.date_type},
    )
    scope = Scope(allowed_join_sns=frozenset({a.join_sn}))
    print("Query IR:", ir.model_dump_json())

    try:
        r = Nl2SqlEngineAdapter().run(ir, scope)
    except EngineError as e:
        print(f"엔진 오류: {e.reason_code} {e.message}", file=sys.stderr)
        return 1

    print("상태:", r.status.value, r.reason_code or "")
    if r.message:
        print("메시지:", r.message)
    print("SQL:", r.sql)
    print("컬럼:", r.columns)
    for row in r.rows[:20]:
        print("  ", row)
    print(f"행 수: {r.effective_row_count} (잘림: {r.truncated}), 0건 사유: {r.empty_reason}")
    print("실행 시간(ms):", r.elapsed_ms)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
