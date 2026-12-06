# query_service

조사 담당자의 질문을 받아 LangGraph 파이프라인으로 처리하고 `POST /query`로 돌려주는 백엔드다.
1주차는 **mock 파이프라인**이다. 4가지 처리 상태(ANSWER/CLARIFY/BLOCK/ABSTAIN) 분기와 API 형식을 먼저 고정하고,
NL2SQL 엔진(`agent/` 의 `nl2sql_core`)과 LLM은 환경변수로 교체 지점에 끼운다 (기본은 둘 다 mock). 아래 명령은 모두 `backend/`에서 실행한다.

## 실행

```bash
cd backend
python -m venv .venv                # Python 3.12 이상 (insurance_common·semantic_layer와 같음)
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ../common            # 공용 계약 패키지 (insurance_common) 먼저
pip install -e ../semantic_layer    # 시맨틱 레이어 (Claude 쓰려면 "../semantic_layer[claude]")
pip install -e ".[dev]"
pytest                              # 평가셋 39문항 4상태 분기 + API 계약 테스트
uvicorn query_service.api:app --reload --port 8000
```

프론트엔드 연결: `API_URL=http://localhost:8000/query streamlit run app.py` (`frontend/`에서)

## API

`POST /query`

```json
{ "session_id": "a1b2c3d4", "question": "그래서 총 얼마 받은 거야", "target": "A" }
```

| 필드 | 규칙 |
| --- | --- |
| `session_id` | 필수. 영문·숫자·`_`·`-` 1~64자. 같은 값이면 대화 맥락(history)을 잇는다 |
| `question` | 필수. 앞뒤 공백 제거 후 1~500자 |
| `target` | 선택. 영문·숫자·한글·`_`·`-` 1~20자 (프론트엔드와 같은 규칙) |

형식이 틀리면 422, 서버 내부 오류는 500 + `{"status": "ERROR", "message": ...}` (내부 오류 내용은 응답에 넣지 않음).

응답은 `frontend/README.md` 제안안과 같고, 추적용 필드 두 개를 더한다. `frontend/client.py`의 `normalize()`는 모르는 필드를 무시하므로 UI 수정은 필요 없다.

```json
{
  "status": "ANSWER | CLARIFY | BLOCK | ABSTAIN",
  "answer": "답변 문장 (없으면 빈 문자열)",
  "message": "재질문·차단·보류 이유 (없으면 null)",
  "clarify_options": ["선택지1", "선택지2"],
  "table": { "columns": ["..."], "rows": [["..."]] },
  "evidence": {
    "applied_rules": [], "scope": {}, "row_count": 3, "truncated": false,
    "empty_reason": "NO_DATA_IN_RANGE | NO_MATCH | null",
    "validation": [{ "check": "...", "result": "통과" }],
    "sql": "...", "query_ir": {}
  },
  "request_id": "로그 추적용 ID",
  "reason_code": "BLOCK_SQL_FRAGMENT 같은 사유 코드 (ANSWER면 null)"
}
```

결과 표(`table`) 형식 (프런트와 합의, 2026-12-05)

- 컬럼명은 한국어. 엔진이 주는 카탈로그 ID(`claim_count` 등)를 응답 만들 때 `column_labels.py`가 시맨틱 레이어 보험 카탈로그 이름으로 바꾼다. 금액 단위는 컬럼명에 넣는다 (`기록된 보험금 지급액 합계(천원)`). 결과 검증·감사 로그는 ID 그대로다.
- 날짜는 `"YYYYMM"` 문자열, 금액·건수는 정수, 빈 값은 `null`.
- 결과가 엔진 행 수 상한(`QUERY_MAX_ROWS`, 기본 10000)을 넘으면 `evidence.truncated=true`. 상태는 ANSWER 그대로이고, `message`에 잘림 안내, `applied_rules`·`validation`에 잘림 표시가 붙는다. 이때 `row_count`는 표시한 행 수이지 전체 건수가 아니다. 합계 검사는 건너뛴다.
- 화면 전용 필드(view, 대상자 요약)는 따로 두지 않는다. UI는 `evidence.query_ir.group_by`에 월 차원(`_month`)이 있으면 타임라인 탭을 띄운다. `query_ir`는 ANSWER일 때 들어간다.

| 상태 | 의미 | 응답 특징 |
| --- | --- | --- |
| ANSWER | 조회해서 답함 | `answer`, `table`, `evidence.sql` |
| CLARIFY | 기준이 모호해 되물음 | `message`, `clarify_options` (선택지를 그대로 다시 보내면 ANSWER) |
| BLOCK | 허용 안 되는 요청, 실행 전 차단 | `message`. `table`은 항상 null |
| ABSTAIN | 데이터·범위 밖이라 보류 | `message`. 기간 밖이면 `empty_reason=NO_DATA_IN_RANGE` |

`GET /health` → `{"status": "ok", "version": "0.1.0"}`

## 그래프 구조

```
START → guard ─(BLOCK)────────────────────────────────→ respond → END
          └→ scope ─(ABSTAIN)─────────────────────────→ respond
               └→ clarify ─(CLARIFY)──────────────────→ respond
                    └→ interpret ─(CLARIFY/BLOCK/ABSTAIN)→ respond
                         ├─(RETRY)→ retry
                         └─(RESOLVED: query_ir)→ engine(ir, scope)
                              ├─(CLARIFY/BLOCK/ABSTAIN)→ respond
                              ├─(RETRY: 실행 전 검사 실패)→ retry
                              └─(EXECUTED)→ validate_result ─(통과: ANSWER)→ respond
                                                 └─(실패)→ retry
          retry ─(재해석 한도 안)→ interpret   (feedback + attempted_ir + previous_ir)
            └─(한도 초과)→ respond (ABSTAIN_SEMANTIC / ABSTAIN_PRECHECK_FAILED / ABSTAIN_RESULT_INVALID)
```

판단 순서는 **차단 → 범위 → 모호성 → 해석 → 조회 → 결과 검증**이다. 차단이 먼저라서 "범위 밖 정보가 섞인 질문은 차단 우선"(S3-06) 규칙이 자연스럽게 지켜진다.

- **실행 전 검사**(허용 대상·금지 컬럼·위험 SQL)는 엔진 책임이다. backend는 따로 검사하지 않고 `EngineResult.status`(BLOCK/ABSTAIN/CLARIFY/RETRY)를 그대로 따른다. 엔진 성공은 `EXECUTED`이고, `ANSWER`는 결과 검증을 통과한 뒤에만 붙는다.
- **결과 검증**은 `validate_result` 노드가 `ResultValidator`로 한다 (표 형식, 0건 원인 표시, 허용 컬럼, 세부 합계 = 전체 합계).
- **해석**은 `interpret` 노드가 `QueryInterpreter`로 한다. 엔진은 질문 원문이 아니라 Query IR과 허용 범위만 받는다: `QueryEngine.run(ir, scope)`. 상태 변환표는 `../common/src/insurance_common/contracts.py` 참고.
- **previous_ir**: 답한(ANSWER) 턴의 Query IR을 State의 `previous_ir`에 세션별로 남기고, 다음 턴 `interpret`에 넘긴다 (후속 질문 맥락).
- **재해석**은 retry 노드가 `interpret`로 돌아가 이전 실패 사유를 feedback으로 넘긴다. 최대 2회(`config.MAX_REINTERPRET_RETRIES`, 처음 포함 최대 3번 실행). 넘으면 ABSTAIN.
- 결과 검증은 `QUERY_SERVICE_ENABLE_RESULT_VALIDATION=false`(또는 `QueryService(enable_result_validation=False)`)로 끌 수 있다. 꺼도 노드는 지나가며 `validation`에 "꺼짐"을 남긴다 (ablation 비교용).

`session_id`는 LangGraph 체크포인터의 `thread_id`로 쓰여 세션별 `history`가 쌓인다 (지금은 메모리 저장이라 서버 재시작 시 사라짐).
같은 `session_id` 요청이 겹치면 세션 잠금으로 한 번에 한 턴씩 실행한다. 이 잠금은 프로세스 안에서만 유효하므로, 워커를 여러 개 띄우면 공유 저장소(예: PostgreSQL) 기반 체크포인터와 잠금으로 바꿔야 한다.

## 교체 지점 (`src/query_service/ports.py`)

| Protocol | 지금 (mock, `mocks.py`) | 나중에 |
| --- | --- | --- |
| `Guard` | 키워드·정규식 차단 규칙 | 정책 가드 + LLM 분류기 (정규식은 1차 방어로 유지 권장) |
| `ScopeChecker` | 범위 밖 키워드, 데이터 기간(2018.06~2020.06, `config.py`) 월 단위 검사 | 시맨틱 레이어 메타 |
| `ClarifyDetector` | 모호한 표현 키워드 | 시맨틱 레이어 CLARIFY로 흡수 예정 |
| `QueryInterpreter` | `MockInterpreter`: 고정 Query IR (`claim_count`, 전체 기간) | `SemanticLayerInterpreter` (`semantic_layer.resolve`) |
| `TargetScopeResolver` | `MockTargetScope`: 숫자 ID는 그대로, 그 밖은 가명번호 1 | 인증·권한 정보로 허용 대상 결정 |
| `QueryEngine` | 고정 mock 답변 (`run(ir, scope)`, 실행 전 검사는 읽기 전용 SELECT만 흉내) | `Nl2SqlEngineAdapter` (`nl2sql_core.engine.run`, `QUERY_SERVICE_ENGINE=nl2sql`) |
| `ResultValidator` | 규칙 기반 결과 검증 (`RuleResultValidator`) | 결과·근거 검증 |

### 시맨틱 레이어 연결 (`adapters/semantic.py`, `wiring.py`)

`SemanticLayerInterpreter`가 `semantic_layer.resolve(SemanticRequest, interpreter)`를 부르고 `SemanticResult`를 바꾼다.
RESOLVED는 `query_ir`를 들고 engine으로, CLARIFY/BLOCK/ABSTAIN은 그대로 응답한다
(사유 코드는 `CLARIFY_SEMANTIC`/`BLOCK_SEMANTIC`/`ABSTAIN_SEMANTIC`, target이 없으면 `CLARIFY_NO_TARGET`).
기본 어댑터는 보험 업무용 카탈로그를 사용한다. `data_reference_month`는 PoC 기준월(기본 2020-06)이다.
Semantic RETRY와 Engine·결과 검증 실패는 턴당 최대 2회의 재시도를 공유한다.
`previous_ir`는 같은 세션의 마지막 ANSWER를 보관한다. `attempted_ir`는 현재 턴의 직전 실패 IR이며, IR 생성 전 실패하면 비어 있다.
`feedback`에는 이번 턴의 해석 오류 설명 또는 실행·검증 실패 코드가 누적된다. 다음 턴은 빈 feedback으로 시작한다.

응답의 `evidence.semantic`은 해석기가 보고한 `semantic_rules`, Python이 적용한 `default_rules`와 검증한 `constraint_rules`, 기간의 해석 기준 `time_basis`를 담는다. 기존 `applied_rules`도 제공한다. CLARIFY 문장과 선택지는 `message`와 `clarify_options`로 전달한다. 같은 세션·대상의 재질문에는 `pending_clarification`으로 원 질문·확인 내용·부분 조건을 전달한다. 대상이 바뀌면 이전 대상의 성공 IR과 미결 상태를 지운다.

| 환경변수 | 값 |
| --- | --- |
| `QUERY_SERVICE_INTERPRETER` | `mock`(기본, LLM 호출 없음) 또는 `claude` |
| `QUERY_SERVICE_CLAUDE_MODEL` | `claude`일 때 모델 ID (없으면 `ANTHROPIC_MODEL`). 키는 `ANTHROPIC_API_KEY` |
| `QUERY_SERVICE_JUDGE` | `off`(기본, B1: interpret → engine) 또는 `claude`(B2: interpret → judge → engine, `QUERY_SERVICE_INTERPRETER=claude`와 `QUERY_SERVICE_MOCK_DATA_ONLY=true` 필요). 감사 로그 `judge` 필드에는 판정 종류와 오류 종류만 남기고 이유 문장은 남기지 않는다 |
| `QUERY_SERVICE_JUDGE_MODEL` | Judge 모델 ID (없으면 `QUERY_SERVICE_CLAUDE_MODEL`, `ANTHROPIC_MODEL` 순) |
| `QUERY_SERVICE_MOCK_DATA_ONLY` | 모의 데이터 전용 배포에서 `true`로 설정해야 Claude 호출 가능 |
| `QUERY_SERVICE_ENGINE` | `mock`(기본, DB 없음) 또는 `nl2sql`(실제 엔진 + PostgreSQL 읽기 전용 계정) |
| `QUERY_SERVICE_DB_CONNECT_TIMEOUT` | `nl2sql`일 때 DB 접속 대기 시간(초, 기본 5) |
| `QUERY_SERVICE_ALLOW_MOCK_SCOPE` | `nl2sql` + mock 허용 범위(`MockTargetScope`, 요청 target을 그대로 허용) 조합은 아무 대상자나 조회되므로 기본으로 서버 시작을 막는다. 모의DB 확인용으로만 `true` (#43) |

승인된 번들에서 자유로운 모의 질문, 같은 대상의 후속 질문 및 동적 재해석을 지원한다. 실제 개인정보·기관 원본 자료·물리 매핑을 포함한 환경에서는 Claude 모드를 사용하지 않는다.

테스트는 가짜 interpreter를 넣으므로 API 키 없이 돈다 (`tests/test_semantic_adapter.py`).

### NL2SQL 엔진 연결 (`adapters/nl2sql.py`)

`Nl2SqlEngineAdapter.run(ir, scope)`는 Agent의 엔진 입구 `nl2sql_core.engine.run(ir, scope)`를 그대로 부른다.
엔진이 컴파일 → 실행 전 검사 → 데이터 기간 확인 → 읽기 전용 실행 → 상태 판정까지 하고, 공용 `insurance_common.EngineResult`를 돌려준다.
어댑터는 결과를 고치지 않는다. DB 접속 실패·시간 초과는 `EngineError` 예외로 올라와 API가 HTTP 500 + `ERROR`로 응답한다.

| 엔진 상태 | backend 처리 |
| --- | --- |
| `EXECUTED` | 결과 검증(`validate_result`) 통과 시 `ANSWER` |
| `RETRY` | interpret로 돌아가 재해석 (한도 넘으면 `ABSTAIN`) |
| `BLOCK` / `CLARIFY` / `ABSTAIN` | 그대로 응답 (표 없음) |

켜는 법 (`backend/`에서):

```bash
pip install -e ../agent            # nl2sql_core 설치 (또는 pip install -e ".[engine]" 전에 먼저)
# DB 접속 정보: 환경변수 또는 backend/.env (agent/.env.example 형식, 읽기 전용 계정만 있으면 된다)
#   POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_READONLY_USER, POSTGRES_READONLY_PASSWORD
python scripts/check_engine_db.py --join-sn <DB에 있는 가명 차주번호>   # 고정 IR로 DB 연결만 확인
QUERY_SERVICE_ENGINE=nl2sql QUERY_SERVICE_ALLOW_MOCK_SCOPE=true uvicorn query_service.api:app --reload  # 모의DB 전용 (#43)
```

`QUERY_SERVICE_INTERPRETER=mock`이면 질문과 상관없이 고정 IR(`claim_count`, 데이터 전체 기간, 사고일 기준)이 엔진으로 간다.
화면의 대상자 ID가 숫자면 그대로 가명 차주번호로 쓰고, 숫자가 아니면(`A` 등) `MOCK_JOIN_SN=1`로 바꾼다.

테스트(`tests/test_nl2sql_adapter.py`)는 가짜 실행기를 넣어 DB 없이 돌고, `nl2sql_core`가 설치돼 있지 않으면 건너뛴다.

바꿀 때는 같은 메서드를 가진 객체를 `Components`에 넣어 `QueryService(components)`로 만든다. 노드·API 코드는 고치지 않는다.

## State 로그 필드

턴마다 `query_service.audit` 로거로 JSON 한 줄을 표준 출력에 남긴다 (`graph/state.py`의 `LOG_FIELDS`). 로깅 설정은 `logging_config.py` 한 곳에서 하고, `create_app()`이 시작할 때 부른다.

| 필드 | 내용 |
| --- | --- |
| `request_id`, `session_id`, `turn`, `received_at`, `pipeline_version` | 추적 정보 |
| `question`, `target` | 입력. `question`은 주민등록번호·전화번호·이메일·카드번호·계좌번호(구분자 포함)·6자리 이상 숫자를 `[MASKED]`로 가려서 남기고, 개인정보 요청으로 차단된 질문(`BLOCK_PII`)은 `[REDACTED:BLOCK_PII]`로 원문을 남기지 않는다. `target`은 가명 ID라 그대로 남긴다 |
| `status`, `reason_code`, `applied_rules` | 판단 결과 |
| `node_trace`, `node_ms`, `latency_ms` | 지나간 노드 순서, 노드별·전체 소요 시간(ms) |
| `query_ir`, `sql`, `row_count`, `truncated`, `empty_reason`, `validation` | 조회 근거 |
| `retry_count`, `retry_reasons` | 재해석 횟수와 시도별 실패 사유 코드 |
| `last_attempt` | 재해석 한도를 넘겨 ABSTAIN으로 끝난 턴의 마지막 시도 `{stage, query_ir, sql}` (#47). 응답 `evidence`에는 넣지 않고 로그에만 남긴다. 다른 턴은 `null` |
| `error` | 오류 |

답변 본문과 표(`answer`, `rows`)는 크기와 개인정보 문제로 로그에 남기지 않는다.

## 파일

| 경로 | 역할 |
| --- | --- |
| `../common/src/insurance_common/contracts.py` | 공용 상태·사유 코드, `EngineResult`, 상태 변환표 (모듈 공동 계약) |
| `src/query_service/contracts.py` | 요청·응답 Pydantic 모델 (API 계약의 기준). 공용 상태 코드를 다시 내보냄 |
| `src/query_service/ports.py` | 교체 지점 Protocol, `Components` |
| `src/query_service/mocks.py` | 1주차 규칙 기반 mock 구현 |
| `src/query_service/adapters/` | 실제 모듈 어댑터 (`semantic.py` 시맨틱 레이어, `nl2sql.py` 엔진) |
| `src/query_service/column_labels.py` | 응답 표 컬럼 ID → 한국어 컬럼명 |
| `src/query_service/wiring.py` | 환경변수로 실제 모듈을 끼우는 `default_components()` |
| `scripts/check_engine_db.py` | 고정 Query IR로 Backend → Engine → DB 연결 확인 |
| `src/query_service/config.py` | 설정값 (데이터 기간, 결과 검증 켜기·끄기, 재해석 최대 횟수) |
| `src/query_service/graph/` | State, 노드, 그래프 조립 |
| `src/query_service/service.py` | 그래프 실행, State → 응답 변환, 감사 로그 |
| `src/query_service/api.py` | FastAPI 앱 |
| `tests/fixtures/eval_questions.json` | 평가셋 39문항과 기대 처리 (20/3/9/7) |
