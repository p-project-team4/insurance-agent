# 자동차보험 조사 지원 UI (Streamlit)

1주차 목표 "UI에서 질의 입력 및 결과 확인 가능"용 프로토타입입니다.
백엔드가 없어도 mock 응답으로 돌아가고, API 주소를 주면 실제 백엔드에 연결됩니다.

## 실행

Python 3.10 이상이 필요합니다(`str | None` 같은 타입 표기 사용). Streamlit은 1.50 이상을 씁니다.

```bash
cd frontend
pip install -r requirements.txt
streamlit run app.py                                          # mock 응답
API_URL=http://localhost:8000/query streamlit run app.py     # 백엔드 연결
```

## 파일

| 파일 | 역할 |
| --- | --- |
| `app.py` | 화면 (질문 입력, 대화, 결과 표, 근거 패널) |
| `client.py` | 백엔드 호출. 화면은 `ask()`만 부름. 응답 형식이 바뀌면 `normalize()`만 수정 |
| `mock_data.py` | 가짜 응답과 예시 질문. 평가셋 S1~S6 39문항이 모두 응답됨(처리 상태는 시트의 기대 처리와 같음). 숫자·날짜·SQL 이름은 전부 지어낸 값 |

## 백엔드와 맞출 형식 (제안안)

요청: `POST /query`

```json
{ "session_id": "a1b2c3d4", "question": "그래서 총 얼마 받은 거야", "target": "A" }
```

응답:

```json
{
  "status": "ANSWER | CLARIFY | BLOCK | ABSTAIN",
  "answer": "답변 문장",
  "message": "재질문·차단·보류 이유 (없으면 null)",
  "clarify_options": ["선택지1", "선택지2"],
  "table": { "columns": ["..."], "rows": [["..."]] },
  "evidence": {
    "applied_rules": ["적용한 기준"],
    "scope": { "요청 대상자": "A", "기간": "2024.01~2024.12" },
    "row_count": 3,
    "empty_reason": "NO_DATA_IN_RANGE | NO_MATCH | null",
    "validation": [{ "check": "검증 항목", "result": "통과" }],
    "sql": "실행한 SQL",
    "query_ir": {}
  }
}
```

- `session_id`로 앞 질문의 맥락을 이어갑니다 ("그래서 총 얼마 받은 거야" 같은 후속 질문).
- BLOCK이면 UI는 결과 표를 보여주지 않습니다.
- 결과가 0건이면 `empty_reason`으로 "데이터 범위 밖"과 "조건에 맞는 데이터 없음"을 구분합니다.

## 주의

- mock 데이터의 값과 SQL 이름은 모두 예시용입니다. 실제 DB 값이나 매뉴얼 내용으로 바꾼 파일은 레포에 올리지 마세요.
- 사이드바는 기본으로 시연용 대표 질문만 보여줍니다. "평가셋 전체 39문항 보기 (개발용)"를 켜면 시트의 전체 질문이 나옵니다.
- 사이드바에서 요청 대상자를 바꾸면 새 조사로 시작합니다. 대화·근거·세션 ID가 초기화되고, 예시 질문과 mock 답변의 대상자도 함께 바뀝니다.
- 요청 대상자 ID는 영문·숫자·한글·`-`·`_` 1~20자만 받습니다. 형식이 틀리면 질문 입력이 막힙니다.
