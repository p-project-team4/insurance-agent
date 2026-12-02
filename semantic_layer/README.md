# Semantic Layer · DRAFT

조사 질문과 선택적 이전 질의 맥락을 지표 중심 Query IR로 변환하는 독립 Python 패키지다. 번들 합성 카탈로그, Mock 데모, Claude 어댑터와 독립 실행 검증을 제공한다. 요청·결과·Query IR 모델은 이 패키지에서 사용하는 **임시 계약(DRAFT)**이다. `RESOLVED`는 조회 의도가 결정됐음을 뜻한다.

## 설치와 실행

Python 3.12 이상을 사용한다. 아래 명령은 이 디렉터리에서 실행한다.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m semantic_layer.demo
python -m pytest
```

Mock 데모는 합성 질문에 고정 IR을 돌려준다. 테스트는 주입한 Mock Client를 사용하며 Claude API 키와 SDK 없이 실행할 수 있다. 실제 호출에는 `claude` 추가 의존성, Structured Outputs를 지원하는 승인된 모델 ID, 로컬 환경의 `ANTHROPIC_API_KEY`가 필요하다.

```sh
python -m pip install -e '.[claude]'
python -m semantic_layer.smoke --model "$ANTHROPIC_MODEL"
```

연결 점검은 번들 합성 카탈로그와 고정 합성 요청 한 건을 전송한다. `RESOLVED`이면 종료 코드 0이다. 네트워크·인증 오류는 호출 실패로 전파한다.

## 호출 흐름과 Interpreter

`resolve(request, interpreter)`는 네 YAML 사전 전체를 시스템 프롬프트에 넣고 요청을 별도의 JSON 메시지로 전달한다. 주입한 해석기의 반환값에 대해 대상 일치, 기간 순서, 지표·조회 항목·집계 기준·규칙 ID 및 상태별 필드를 검증한다.

`Interpreter`는 `(prompt: str, request_json: str) -> SemanticResult` 형태의 호출 규약이다. Mock 데모는 고정 응답 해석기를 주입하고, Claude 어댑터는 `claude_interpreter(model)`로 생성해 SDK의 `messages.parse(output_format=SemanticResult)`를 호출한다. Claude 모델은 실행 시 `--model`로 선택한다. 다른 모델 제공자를 붙일 때는 같은 호출 규약을 구현한 해석기를 주입하면 `resolve`의 요청 구성과 후속 검증을 재사용할 수 있다.

| 입출력 | 필드와 의미 |
| --- | --- |
| SemanticRequest | 질문, 가명 대상 ID, 데이터 기준월(YYYY-MM), 선택적 이전 IR. 세션 이력의 조회·저장은 호출 측이 맡는다. |
| QueryIR (임시 계약) | 대상, 역할, 지표 ID 목록, 조회 항목, 기간·날짜 기준, 그룹 기준. 물리 SQL 실행 전의 논리 표현이다. |
| SemanticResult | RESOLVED에만 IR을 포함한다. CLARIFY에는 재질문, BLOCK·ABSTAIN에는 각각 차단·보류 이유를 담는다. 적용 규칙 ID를 함께 반환한다. |

## 업무 지식과 데이터 경계

배포본의 `entities.yaml`, `metrics.yaml`, `dimensions.yaml`, `rules.yaml`은 이 데모를 위해 새로 작성한 합성 자료다. 기존 로컬 카탈로그는 복사하거나 내용을 변환할 필요 없이 오프라인 해석기에 연결할 수 있다.

```python
from pathlib import Path
from semantic_layer import resolve

# request와 local_interpreter는 호출자가 준비한다. 외부 전송이 없는 해석기를 사용한다.
result = resolve(request, local_interpreter, catalog_dir=Path("/local/approved/catalog"))
```

로더는 네 사전의 ID와 하위 정의를 보존한다. 실제 전처리 DB와 대조하기 전까지 모든 테이블·컬럼·식별키 매핑은 후보다. Claude 어댑터는 번들 카탈로그로 만든 프롬프트만 허용한다. 외부 호출에는 공유가 허용된 합성 질문·가명 ID·이전 IR만 넣는다.

## 실제 Claude 검증

Python 3.12.16, Claude SDK 2.15.0, `claude-haiku-4-5`로 V1의 실제 smoke를 실행해 `RESOLVED`와 종료 코드 0을 확인했다.

기준 프롬프트 V0(`3f961b7`)와 필드 설명을 보강한 V1을 같은 모델, 합성 질문, 카탈로그, 출력 스키마와 검증 로직으로 각각 10회 교차 실행했다. V0에서는 Claude가 `subject`에 요청 대상 대신 카탈로그의 사건 유형 ID를 반환해 Python 대상 검증이 10건 모두 차단했다.

| 지표 | V0 | V1 |
| --- | ---: | ---: |
| 검증 후 `RESOLVED` | 0/10 | 10/10 |
| 기대 Query IR 전체 일치 | 0/10 | 10/10 |
| API 오류 / SDK 오류 | 0 / 0 | 0 / 0 |

이 결과는 **합성 질문 한 건을 모델 하나에서 반복 실행한 실험**에 한정된다. 실제 보험 업무 질의 전반, 다른 질의 유형이나 모델에서의 정확도는 평가 범위 밖이다.

## 후속 작업

- 공동 Query IR의 역할·지표·집계 단위, 기간 기준, 허용 ID와 상태 변환을 합의한다.
- 실제 업무용 카탈로그의 스키마 매핑, 집계 단위, 배포 및 외부 전송 범위를 데이터 담당과 검토한다.
- LangGraph 연동에서 대상과 기준월의 출처, 세션별 이전 IR 전달, 재질문 처리를 정한다.
- NL2SQL 연동에서 IR 컴파일, 실행 전 검증 및 결과 검증의 책임을 정한다.
