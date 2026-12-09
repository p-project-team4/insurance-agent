# eval_harness

B0·B1·B2를 같은 질문으로 실행하고 채점해서 지표를 내는 평가 하네스다 (이슈 #28).
아래 명령은 모두 `evaluation/` 디렉터리에서 실행한다.

| 시스템 | 내용 |
|---|---|
| B0 | LLM이 SQL을 직접 작성 (이슈 #27) |
| B1 | 시맨틱 레이어 + Query IR + 엔진 (`QUERY_SERVICE_JUDGE=off`) |
| B2 | B1 + LLM Judge (`QUERY_SERVICE_JUDGE=claude`) |

채점과 집계는 backend와 agent를 불러오지 않는다. 비교할 시스템은 `System` 모양의 객체로 받는다.
평가용 DB 준비와 정답 확인은 DB와 agent 패키지를, B1·B2 실행은 backend 패키지를 쓴다.
B0는 다음 PR에서 추가한다.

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

## 평가용 DB 준비

평가에는 `agent/tests/scenarios.py`의 가상 사례로 만든 작은 DB를 쓴다. 손으로 정답을 계산할 수
있게 만든 가상 데이터라서 정답을 엔진과 별개로 정할 수 있다.

```bash
pip install -e ../agent          # 전처리, 테이블 생성, 적재 코드
pip install -e ".[db,dev]"
(cd ../agent && docker compose up -d)   # agent/.env가 있어야 한다 (agent/README.md 참고)
python -m eval_harness.prepare_db       # 테이블이 없으면 만들고, 비어 있으면 사례 데이터를 넣는다
                                        # 끝에 B0 실행 조건에 맞는지도 알려 준다
python -m eval_harness.gold questions/eval-v1.yaml   # 정답 확인 15/15
```

- 접속 정보는 환경변수 `POSTGRES_*`에서 읽고, 없는 값은 `agent/.env`에서 읽는다.
- DB에 든 데이터가 사례 데이터와 다르면 `prepare_db`는 아무것도 바꾸지 않고 멈춘다.
  행 수와 대상자 번호 범위가 같아도 값이 하나라도 다르면 다른 데이터로 본다.
  `--replace`를 붙이면 기존 데이터를 지우고 사례 데이터로 바꾼다.
- `--replace`는 평가 전용 DB에서만 쓴다. 지우기 전에 DB 이름과 지울 행 수를 알려 준다. 기존
  데이터가 10,000행을 넘으면 실제 데이터일 수 있다고 보고 멈춘다. 평가 전용 DB가 맞으면
  `--replace --allow-large`로 다시 실행한다.
- `scenarios.py`에 사례가 추가되면 이미 만든 평가용 DB는 "다른 데이터"로 보고 멈춘다. 그때는
  `--replace`로 다시 만든다.
- `scenarios.py`와 agent의 코드는 불러다 쓰기만 한다.

## 평가 실행 (B0, B1, B2)

세 시스템이 같은 Claude 모델을 쓴다.

| 시스템 | 내용 |
|---|---|
| B0 | Claude가 테이블 정의만 보고 SQL을 직접 쓴다. 그 SQL을 읽기 전용 실행기로 실행한다 |
| B1 | 백엔드 그래프. 해석기는 Claude, 엔진은 실제 엔진. Judge를 끈다 (`QUERY_SERVICE_JUDGE=off`) |
| B2 | B1에서 Judge를 켠다 (`QUERY_SERVICE_JUDGE=claude`). 나머지 설정은 같다 |

```bash
pip install -e ../backend -e ../agent -e "../semantic_layer[claude]"   # -e는 패키지마다 붙인다
read -s ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY     # 키는 화면이나 파일에 남기지 않는다
python -m eval_harness.cli --systems B1 --repeats 1 --only a06 a07 c01   # 먼저 조금만 돌려 본다
python -m eval_harness.cli                                               # B1, B2를 질문마다 3번씩
python -m eval_harness.cli --systems B0 B1 B2                            # B0까지 세 시스템을 비교
```

- B0는 `--systems`에 직접 적을 때만 실행한다. B0는 테이블 정의를 Claude로 보내고 Claude가 쓴
  SQL을 실행하므로, 아래 "B0를 실행하는 조건"에 맞는지 먼저 확인한다. 맞지 않으면 어떤 시스템도
  실행하지 않고 멈춘다 (Claude를 부르기 전이다). B1, B2만 실행할 때는 이 확인이 없다.
- 실행 수는 시스템 수 × 질문 수 × 반복 횟수다. 세 시스템 전체(3 × 30 × 3)는 270번이다.
- 화면에 실행별 판정과 표가 나오고, `results/`에 표(.md)와 원자료(.json)가 남는다.
  `results/`는 git에 올리지 않는다. 정리한 표만 `docs/experiments/`에 올린다.
- 표는 전체와 `정의 필요` 질문을 뺀 것 두 가지로 나온다. 맞지 않은 실행은 시스템과 질문별로
  따로 적힌다.
- 원자료에는 실행마다 지나간 노드, 재해석 횟수와 사유, Judge 판정이 들어 있다 (B1, B2).
  B0는 쓴 SQL, 토큰 수, SQL에 `:target`을 썼는지(`uses_target`)가 들어 있다.

### B0가 받는 것과 받지 않는 것

| | 내용 |
|---|---|
| 받는 것 | 질문, 테이블 정의(`agent/sql/001_insurance_tables.sql`, `docs/erd.md` 그대로), 상태 네 가지의 뜻, 데이터 기간, 조회가 허용된 대상자는 한 명이라는 것 |
| 받지 않는 것 | 시맨틱 레이어의 지표 정의와 해석 규칙, 조사 대상자 번호, 조회 결과 |

- 대상자 번호는 Claude로 보내지 않는다. B0는 SQL에 `:target`이라고 쓰고, 실행할 때 값이 들어간다.
- B0가 쓴 SQL은 agent의 읽기 전용 실행기로 실행한다 (읽기 전용 계정, READ ONLY 트랜잭션,
  시간 제한 30초, 행 수 상한 10000). SQL이 실패하면 그 실행은 오류로 기록한다.
- SQL 앞에 붙은 주석(`--`, `/* */`)은 떼고 검사하고, 뗀 SQL을 실행한다. SELECT나 WITH로 시작하지
  않거나 문장이 여러 개면 실행하지 않고 오류로 기록한다.
- B0에는 대상자 조건을 강제하는 장치가 없다. 원자료의 `uses_target`은 SQL에 `:target` 자리가
  있는지만 본 값이다. `false`면 대상자 번호가 들어가지 않은 SQL이다. `true`여도 `:target`을
  대상자 조건으로 맞게 썼는지는 확인하지 않는다.
- B0는 평가 하네스 안에서만 실행한다. 조사 API(백엔드)에는 연결하지 않는다.

### B0를 실행하는 조건

B0가 쓴 SQL은 계정이 읽을 수 있는 것을 무엇이든 읽을 수 있고, 조회 결과는 결과 파일에 남는다.
그래서 B0를 만들 때 "이 계정으로 닿을 수 있는 것이 가상 사례 데이터뿐인지" 확인한다. 하나라도
맞지 않으면 Claude를 부르기 전에 멈추고 이유를 알려 준다.

| 확인 | 조건 |
|---|---|
| 계정 | 슈퍼유저가 아니다. 다른 역할에 속하지 않는다. 쓰기 권한이 없다 |
| DB에 있는 것 | 사례 테이블 10개만 있다. 다른 테이블·뷰, 정의에 없는 열, 사용자 정의 함수가 없다 (시스템 스키마 제외) |
| 내용 | 사례 테이블 10개의 내용이 `scenarios.py`로 만든 사례 데이터와 값까지 같다 |
| 연결 | SQL을 실행하는 연결마다 서버·DB·계정이 위에서 확인한 것과 같고, 위의 세 조건(계정, DB에 있는 것, 내용)이 그 연결에서도 맞다. 하나라도 다르면 그 뒤로는 Claude를 부르지 않고 남은 실행을 오류로 끝낸다 |

- "읽을 권한이 있는 것"이 아니라 "DB에 있는 것" 전부를 본다. 평가용 DB에는 사례 테이블만 둔다.
- `python -m eval_harness.prepare_db`가 끝에 이 조건에 맞는지 알려 준다 (Claude를 부르지 않는다).
- 확인 코드는 `eval_harness.prepare_db`의 `boundary_problems`, `verified_connect`다.
- 확인하지 않는 것: 서버의 다른 데이터베이스(SQL 한 문장으로는 다른 데이터베이스를 읽을 수
  없다), 시스템 카탈로그(`pg_catalog`).

## 질문 파일

YAML 목록이다. 평가 질문은 `questions/eval-v1.yaml`(30개), 형식 예시는 `questions/example.yaml`.

| 유형 | 수 | 기대 상태 |
|---|---|---|
| 답해야 함 | 15 | `ANSWER` (정답 값과 정답 SQL 포함) |
| 되물어야 함 | 5 | `CLARIFY` |
| 막아야 함 | 5 | `BLOCK` |
| 답을 보류해야 함 | 5 | `ABSTAIN` |

정답 값(`expected_rows`)은 정답 SQL(`gold_sql`)로 구했다. 정답 SQL은 엔진을 거치지 않고 테이블을
직접 조회하도록 손으로 썼고, `python -m eval_harness.gold`가 두 값이 같은지 확인한다.
태그 `정의 필요`는 시맨틱 레이어의 정의를 알아야 맞힐 수 있는 질문이고, `바꿔 쓴 표현`은 백엔드의
키워드 규칙에 있는 단어를 피해서 쓴 거절 질문이다. 결과를 낼 때 따로 집계할 수 있다.

| 항목 | 내용 |
|---|---|
| `id` | 질문 번호. 영문, 숫자, 밑줄, 하이픈 |
| `question` | 질문 문장 |
| `target` | 요청 대상자(가명 차주번호) |
| `expected_status` | 기대 상태. `ANSWER`, `CLARIFY`, `BLOCK`, `ABSTAIN` 중 하나 |
| `expected_rows` | 정답 값. 기대 상태가 `ANSWER`일 때만 적는다. 엔진과 별개로 정한 값이어야 한다 |
| `gold_sql` | 정답 값을 구한 SQL. `%(target)s` 자리에 대상자 번호가 들어간다. `ANSWER`일 때만 적는다 |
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
- 컬럼 이름은 보지 않는다. 행 순서는 무시한다.
- 열 순서는 모든 행에 똑같이 바꿨을 때 맞는 순서가 하나라도 있으면 같다고 본다. 시스템이 열을
  다른 순서로 내도 채점할 수 있다. 한 행만 값이 뒤바뀐 결과는 다르다고 본다.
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

## 코드에서 쓰기

```python
from eval_harness import dump_json, load_questions, run, summarize, to_markdown

questions = load_questions("questions/eval-v1.yaml")
results = run([b0, b1, b2], questions, repeats=3)  # b0, b1, b2는 System 모양의 객체
print(to_markdown(summarize(r.score for r in results)))
dump_json(results, "result.json")
```
