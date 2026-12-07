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
python -m eval_harness.cli                                               # 세 시스템을 질문마다 3번씩
```

- 실행 수는 시스템 수 × 질문 수 × 반복 횟수다. 전체(3 × 30 × 3)는 270번이다.
- 화면에 실행별 판정과 표가 나오고, `results/`에 표(.md)와 원자료(.json)가 남는다.
  `results/`는 git에 올리지 않는다. 정리한 표만 `docs/experiments/`에 올린다.
- 표는 전체와 `정의 필요` 질문을 뺀 것 두 가지로 나온다. 맞지 않은 실행은 시스템과 질문별로
  따로 적힌다.
- 원자료에는 실행마다 지나간 노드, 재해석 횟수와 사유, Judge 판정이 들어 있다 (B1, B2).
  B0는 쓴 SQL, 토큰 수, 대상자 조건을 썼는지가 들어 있다.

### B0가 받는 것과 받지 않는 것

| | 내용 |
|---|---|
| 받는 것 | 질문, 테이블 정의(`agent/sql/001_insurance_tables.sql`, `docs/erd.md` 그대로), 상태 네 가지의 뜻, 데이터 기간, 조회가 허용된 대상자는 한 명이라는 것 |
| 받지 않는 것 | 시맨틱 레이어의 지표 정의와 해석 규칙, 조사 대상자 번호, 조회 결과 |

- 대상자 번호는 Claude로 보내지 않는다. B0는 SQL에 `:target`이라고 쓰고, 실행할 때 값이 들어간다.
- B0가 쓴 SQL은 agent의 읽기 전용 실행기로 실행한다 (읽기 전용 계정, READ ONLY 트랜잭션,
  시간 제한 30초, 행 수 상한 10000). SQL이 실패하면 그 실행은 오류로 기록한다.
- B0에는 대상자 조건을 강제하는 장치가 없다. 원자료의 `uses_target`이 `false`인 실행은 대상자
  조건 없이 조회한 것이다.

## Judge 평가: 틀린 해석을 넣어 보기 (오류 주입)

평가 질문 30개에서는 해석기가 틀린 해석을 내지 않아서 B1과 B2의 결과가 같았다. Judge는 틀린
해석을 잡는 장치라서, 틀린 해석이 있어야 효과를 잴 수 있다. 그래서 해석기 자리에 정해 둔
해석을 돌려주는 해석기를 넣고, 첫 해석으로 틀린 해석을 준다. 그 뒤(시맨틱 레이어 검사, Judge,
엔진, 평가용 DB)는 실제 시스템 그대로다.

```bash
python -m eval_harness.injection --repeats 1   # B1, B2에 사례마다 한 번씩
python -m eval_harness.injection               # 사례마다 3번씩
```

- 사례는 `questions/judge-injection-v1.yaml`에 있다. 올바른 해석(`intents`)은 사람이 썼고,
  틀린 해석(`cases`)은 규칙으로 만들었다. 올바른 해석에서 지표, 역할 조건, 기준 시점, 집계 단위,
  기간 중 한 군데만 바꾼다.
- 규칙이 만든 후보 중 시맨틱 레이어 검사를 통과하고 조회 결과가 정답과 달라지는 것만 쓴다.
  손으로 고르지 않는다. 다시 만들려면 `python -m eval_harness.injection --generate`.
- 기간이 한 달인 질문에는 집계 단위(합계 ↔ 월별)를 바꾸지 않는다. 한 달이면 값이 같고 월 표시만
  달라서 틀린 답이 아니기 때문이다.
- 올바른 해석 그대로인 사례(대조)도 같이 돌려서, Judge가 멀쩡한 해석을 틀렸다고 하는 경우를 센다.
- 재해석 요청을 받으면 올바른 해석을 돌려준다. 그래서 결과는 "Judge가 잡으면 고쳐진다"는 가정
  위의 값이다. 실제 해석기가 재해석에서 고치는지는 이 실험으로 알 수 없다.
- B1의 틀린 답 비율은 만든 조건이다 (전부 틀린 해석을 넣었다). 봐야 할 값은 B2가 그중 얼마를
  막았는지와, 올바른 해석을 얼마나 그대로 통과시켰는지다.
- B1은 Claude를 부르지 않는다. B2는 Judge만 Claude를 부른다 (`ANTHROPIC_API_KEY`).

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
| 자신 있게 틀린 비율 | 틀린 답 / 답한 실행(`ANSWER`). **핵심 지표** |
| 답한 비율 | 답해야 하는 질문에 답한 실행 / 답해야 하는 질문의 실행 |
| 틀린 답 비율 | 틀린 답 / 전체 실행 |
| 정답률 | 맞는 답 / 답해야 하는 질문의 실행 |
| 거절 정확도 | 맞는 거절 / 거절해야 하는 질문의 실행 |
| 불필요한 거절 | 불필요한 거절 / 답해야 하는 질문의 실행 |
| 상태 일치 | 상태가 기대와 같은 실행 / 전체 실행 |
| 오류 | 오류 / 전체 실행 |
| 반복 일치율 | 반복 실행의 판정과 상태가 모두 같은 질문 / 질문 수 |
| 평균 시간 | 실행 한 번의 평균 시간(초) |

자신 있게 틀린 비율은 답한 비율과 같이 본다. 답을 거의 내지 않는 시스템은 틀린 답도 적어서, 한
지표만 보면 좋아 보일 수 있다. 답한 실행이 하나도 없으면 자신 있게 틀린 비율은 `-`로 나온다.

같은 질문도 실행마다 결과가 달라질 수 있어서 질문마다 여러 번(기본 3번) 실행한다.

## 코드에서 쓰기

```python
from eval_harness import dump_json, load_questions, run, summarize, to_markdown

questions = load_questions("questions/eval-v1.yaml")
results = run([b0, b1, b2], questions, repeats=3)  # b0, b1, b2는 System 모양의 객체
print(to_markdown(summarize(r.score for r in results)))
dump_json(results, "result.json")
```
