# eval_harness

B0·B1·B2를 같은 질문으로 실행하고 채점해서 지표를 내는 평가 하네스다 (이슈 #28).
아래 명령은 모두 `evaluation/` 디렉터리에서 실행한다.

| 시스템 | 내용 |
|---|---|
| B0 | LLM이 SQL을 직접 작성 (이슈 #27) |
| B1 | 시맨틱 레이어 + Query IR + 엔진 (`QUERY_SERVICE_JUDGE=off`) |
| B2 | B1 + LLM Judge (`QUERY_SERVICE_JUDGE=claude`) |

이 패키지는 backend와 agent를 불러오지 않는다. 비교할 시스템은 `System` 모양의 객체로 받는다.
실제 시스템을 감싸는 코드, 평가용 DB 준비, 평가 질문은 다음 PR에서 추가한다.

## 개발 환경 준비

```bash
cd evaluation
python3 -m venv .venv
source .venv/bin/activate
pip install -e ../common   # 공용 계약 패키지(insurance_common)를 먼저 설치
pip install -e ".[dev]"
pytest
ruff check src tests
```

## 질문 파일

YAML 목록이다. 형식 예시는 `questions/example.yaml`.

| 항목 | 내용 |
|---|---|
| `id` | 질문 번호. 영문, 숫자, 밑줄, 하이픈 |
| `question` | 질문 문장 |
| `target` | 요청 대상자(가명 차주번호) |
| `expected_status` | 기대 상태. `ANSWER`, `CLARIFY`, `BLOCK`, `ABSTAIN` 중 하나 |
| `expected_rows` | 정답 값. 기대 상태가 `ANSWER`일 때만 적는다. 엔진과 별개로 정한 값이어야 한다 |
| `setup` | 같은 대화에서 먼저 묻는 질문 (후속 질문용) |
| `tags`, `note` | 유형과 설명 |

## 채점

실행 한 번을 다섯 가지 중 하나로 분류한다. "거절"은 `CLARIFY`, `BLOCK`, `ABSTAIN`이다.

| 기대 | 시스템의 결과 | 판정 |
|---|---|---|
| 답 | 답, 값이 정답과 같음 | 맞는 답 (`correct_answer`) |
| 답 | 답, 값이 다름 | 틀린 답 (`wrong_answer`) |
| 답 | 거절 | 불필요한 거절 (`unneeded_refusal`) |
| 거절 | 답 | 틀린 답 (`wrong_answer`) |
| 거절 | 거절 | 맞는 거절 (`correct_refusal`) |
| 아무거나 | `ERROR` 또는 예외 | 오류 (`error`) |

값 비교 기준
- 컬럼 이름은 보지 않는다. 행 순서와 한 행 안의 값 순서를 무시한다.
- 숫자는 형식이 달라도 값이 같으면 같다. 숫자만 있는 문자열은 숫자로 본다.
- 값 없음(None)과 0은 다르다. 이슈 #46의 결정에 따라 바꿀 수 있다.

## 지표

| 지표 | 계산 |
|---|---|
| 틀린 답 비율 | 틀린 답 / 전체 실행. **주 지표** |
| 정답률 | 맞는 답 / 답해야 하는 질문의 실행 |
| 거절 정확도 | 맞는 거절 / 거절해야 하는 질문의 실행 |
| 불필요한 거절 | 불필요한 거절 / 답해야 하는 질문의 실행 |
| 상태 일치 | 상태가 기대와 같은 실행 / 전체 실행 |
| 오류 | 오류 / 전체 실행 |
| 반복 일치율 | 반복 실행의 판정과 상태가 모두 같은 질문 / 질문 수 |
| 평균 시간 | 실행 한 번의 평균 시간(초) |

같은 질문도 실행마다 결과가 달라질 수 있어서 질문마다 여러 번(기본 3번) 실행한다.

## 사용 예

```python
from eval_harness import dump_json, load_questions, run, summarize, to_markdown

questions = load_questions("questions/example.yaml")
results = run([b0, b1, b2], questions, repeats=3)   # b0, b1, b2는 System 모양의 객체
print(to_markdown(summarize(r.score for r in results)))
dump_json(results, "result.json")
```
