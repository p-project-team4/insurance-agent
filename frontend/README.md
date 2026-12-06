# 자동차보험 조사 지원 UI (Streamlit)

요청 대상자에 대해 자연어로 질문하면 조회 결과와 근거를 함께 보여 주는 조사 지원 화면입니다.
백엔드가 없어도 mock 응답으로 돌아가고, API 주소를 주면 실제 백엔드(`backend/`)에 연결됩니다.

## 실행

Python 3.10 이상이 필요합니다(`str | None` 같은 타입 표기 사용). Streamlit은 1.50 이상을 씁니다.

```bash
cd frontend
pip install -r requirements.txt
streamlit run app.py                                          # mock 응답
API_URL=http://localhost:8000/query streamlit run app.py     # 백엔드 연결
```

백엔드 실행 방법은 `backend/README.md`를 봅니다. Windows PowerShell에서는 `$env:API_URL="http://localhost:8000/query"; streamlit run app.py`로 실행합니다.

## 테스트

```bash
cd frontend
pip install pytest
pytest tests
```

다음 질문 추천, 회신 보고서, 사유 코드, 백엔드 오류 처리를 확인합니다.

## 파일

| 파일 | 역할 |
| --- | --- |
| `app.py` | 화면 (질문 입력, 대화, 결과 표, 근거 패널) |
| `client.py` | 백엔드 호출. 화면은 `ask()`만 부름. 응답 형식이 바뀌면 `normalize()`만 수정. 422·500·연결 실패·타임아웃(60초)을 나눠 안내 |
| `mock_data.py` | 가짜 응답과 예시 질문. 평가셋 S1~S6 원문 39문항이 모두 응답됨(처리 상태는 평가셋의 기대 처리와 같음). 숫자·날짜·SQL 이름은 전부 지어낸 값 |
| `next_questions.py` | 다음 질문 추천. 평가셋 원문 순서로 다음 턴 질문을 고름 (LLM 호출 없음) |
| `report.py` | 회신 보고서 초안(마크다운) 생성 |
| `ui_extras.py` | 다음 질문 버튼, "보고서에 추가" 버튼, 회신 보고서 패널 |
| `semantic.py` | 조회 근거: `evidence.semantic`(해석 규칙·기간 해석 기준)과 Query IR을 한국어로 정리. 이름 기준은 `semantic_layer/.../insurance_catalog/*.yaml` |
| `workbench.py` | 워크벤치 화면 조각: 요청 건 바, 처리 과정, 해석 결과, 조회 이력 |
| `views.py` | 결과 탭(표 / 타임라인 / 연결 표) 판단과 표시 값 (쉼표, 월 표시) |
| `reason_codes.py` | 사유 코드(`reason_code`) 한국어 설명. 기준은 `docs/status-criteria.md` |
| `tests/` | pytest 테스트 |

## 화면 기능

화면은 "조사 워크벤치" 구성입니다: 위쪽 **요청 건 바**, 가운데 **질의·결과**, 오른쪽 **근거 / 회신 보고서 / 조회 이력** 탭. 모든 값은 이미 받은 응답과 대화 기록에서 만들며, 백엔드 추가 호출이나 LLM 호출은 없습니다.

- **요청 건 바:** 요청 번호(직접 입력, 회신 보고서에 들어감), 요청 대상자, 조사 상태(대기 / 조사 중 / 회신 준비), 질문 수, 마지막 처리, 차단·보류 수, 보고서 항목 수. 사고·청구 건수 같은 조회 값은 넣지 않습니다.
- **처리 과정 (근거 탭):** 요청 이해 → 데이터 조회 → 답변 검증 중 어디까지 통과했고 어디서 재질문·차단·보류됐는지 표시합니다. 처리 상태와 사유 코드로 판단합니다.
- **조회 근거 (근거 탭):** 시맨틱 레이어가 보낸 해석 근거를 먼저 보여 주고, 규칙 id는 "상세 규칙 ID 보기"로 펼칩니다.
  - 해석된 조회 조건: 조사 대상, 조회 지표, 조회 기간, 기간 기준(기간에 쓴 날짜), 묶는 기준(`group_by`와 `dimensions`를 합침), 기간 해석(`evidence.semantic.time_basis`, 예: 데이터 기준월 기준)
  - 해석 규칙: 해석 시 참고한 업무 규칙(`semantic_rules`, 준수 여부를 검증한 결과는 아님), 기본 적용 조건(`default_rules`), 해석 제약 조건 통과(`constraint_rules`)
  - 아래 "적용한 기준"에는 `applied_rules` 중 위에서 보여 준 규칙 id를 빼고 문장만 표시 (보고서도 같음)
  - 규칙·지표 이름은 시맨틱 카탈로그 기준이며, 표에 없는 id는 id 그대로 보여 줍니다.
  - semantic이 없으면 해석 규칙·상세 규칙 ID·기간 해석은 숨기고, Query IR이 있으면 조회 조건은 그대로 표시합니다.
- **조회 이력 탭:** 시각, 처리 상태, 질문, 사유, 요청 ID. "근거"를 누르면 근거 탭에 그 답변이 보입니다.

- **처리 상태:** ANSWER는 답변과 결과 표, CLARIFY는 선택지 버튼, BLOCK은 차단 안내(결과 표 없음), ABSTAIN은 보류 안내를 보여 줍니다. BLOCK·ABSTAIN·CLARIFY에는 사유 코드를 한국어로 함께 표시합니다.
- **결과 탭:** 표는 항상 보여 줍니다. `evidence.query_ir`의 `group_by`·`dimensions`에 월 차원(id가 `_month`로 끝남)이 있고 서로 다른 달이 2개 이상이면 **타임라인** 탭을, 표에 가명 ID 열과 역할 열이 함께 있으면 **연결 표** 탭을 추가합니다. 백엔드에 새 필드를 요구하지 않고 응답에 있는 값만 씁니다. 숫자 열은 천 단위 쉼표로 표시합니다.
- **근거 패널:** 적용 기준, 조회 범위, 집계 행 수, 검증 결과, 사유, 요청 ID, SQL·Query IR(접기)을 보여 줍니다. 결과가 0건이면 "데이터 범위 밖"과 "조건에 맞는 데이터 없음"을 구분합니다.
- **다음 질문 추천:** 마지막 답변 아래에 같은 시나리오의 다음 질문을 최대 2개 버튼으로 띄웁니다. 재질문 선택지를 고른 뒤에도 흐름을 이어 가고, 이미 한 질문은 다시 추천하지 않습니다. CLARIFY일 때는 선택지가 우선이라 띄우지 않습니다.
- **회신 보고서 초안:** 답변 아래 "보고서에 추가"로 담은 응답을 확인된 사항 / 제공하지 않은 항목 / 유의사항으로 정리하고 `.md`로 내려받습니다. 차단(BLOCK)된 질문은 식별정보가 들어 있을 수 있어 원문 대신 사유만 넣고, SQL은 넣지 않습니다. 새 조사를 시작하거나 대상자를 바꾸면 비워집니다.

## 백엔드 응답 형식

요청: `POST /query`

```json
{ "session_id": "a1b2c3d4", "question": "그래서 총 얼마 받은 거야", "target": "1" }
```

응답:

```json
{
  "request_id": "요청 ID",
  "status": "ANSWER | CLARIFY | BLOCK | ABSTAIN",
  "reason_code": "BLOCK_PII 등 (ANSWER면 null)",
  "answer": "답변 문장",
  "message": "재질문·차단·보류 이유 (없으면 null)",
  "clarify_options": ["선택지1", "선택지2"],
  "table": { "columns": ["..."], "rows": [["..."]] },
  "evidence": {
    "semantic": { "semantic_rules": [], "default_rules": [], "constraint_rules": [], "time_basis": "data_reference_month=2020-06" },
    "applied_rules": ["적용한 기준"],
    "scope": { "요청 대상자": "1", "기간": "2024.01~2024.12" },
    "row_count": 3,
    "empty_reason": "NO_DATA_IN_RANGE | NO_MATCH | null",
    "validation": [{ "check": "검증 항목", "result": "통과" }],
    "sql": "실행한 SQL",
    "query_ir": {}
  }
}
```

- 형식의 기준은 `backend/README.md`와 `backend/src/query_service/contracts.py`입니다.
- 결과 표 값 형식: 컬럼명은 한국어(금액 단위는 컬럼명에, 예: `지급액(천원)`), 날짜는 `"YYYYMM"` 글자, 금액·건수는 정수, 빈 값은 `null`.
- `session_id`로 앞 질문의 맥락을 이어갑니다 ("그래서 총 얼마 받은 거야" 같은 후속 질문).
- CLARIFY 선택지를 누르면 그 문장을 새 질문으로 다시 보냅니다.
- 질문은 1~500자입니다. 입력창도 500자로 제한합니다.

## 주의

- mock 데이터의 값과 SQL 이름은 모두 예시용입니다. 실제 DB 값이나 매뉴얼 내용으로 바꾼 파일은 레포에 올리지 마세요.
- 사이드바는 기본으로 시연용 대표 질문만 보여줍니다. "평가셋 전체 39문항 보기 (개발용)"를 켜면 원문 39문항이 나옵니다. 평가셋 전체(183문항)는 팀 시트에서 관리합니다.
- 사이드바에서 요청 대상자를 바꾸면 새 조사로 시작합니다. 대화·근거·세션 ID·회신 보고서가 초기화되고, 예시 질문과 mock 답변의 대상자도 함께 바뀝니다.
- 요청 대상자 ID는 영문·숫자·한글·`-`·`_` 1~20자만 받습니다. 형식이 틀리면 질문 입력이 막힙니다.
- 실제 엔진(API 연결)은 대상자를 숫자 가명 차주번호(`join_sn`)로만 조회합니다. API 연결 상태에서 숫자가 아닌 값을 넣으면 사이드바에 안내가 나옵니다.
- **시연용 요청 대상자: `1`** (TODO #48: 팀이 정한 번호로 바꾸기). 사이드바 기본값이며 `app.py`의 `DEMO_TARGET`에서 바꿉니다. mock 데이터의 `"A"`는 이 값으로 자동 치환되는 자리표시자라 따로 바꾸지 않습니다.
