# Semantic Layer · DRAFT

조사 질문과 이전 대화의 조회 의도를 지표 중심 Query IR로 변환하는 독립 Python 패키지다. SQL 실행, 사기 판정, LangGraph 상태 관리와 UI 응답 생성은 호출 측 담당 범위다. 이 패키지의 모델은 공동 계약 초안이다.

## 설치와 실행

Python 3.12 이상을 사용한다. 아래 명령은 이 디렉터리에서 실행한다.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m semantic_layer.demo
python -m pytest
```

Mock 데모는 합성 질문에 고정 IR을 돌려준다. Claude 테스트는 주입한 Mock Client를 사용하며 키와 SDK 없이 실행할 수 있다. 실제 연결 점검은 권한 승인 후 별도로 실행한다. 승인된 모델 ID와 로컬 환경의 `ANTHROPIC_API_KEY`가 필요하다.

```sh
python -m pip install -e '.[claude]'
python -m semantic_layer.smoke --model "$ANTHROPIC_MODEL"
```

연결 점검은 번들 합성 카탈로그와 고정 합성 요청 한 건을 전송한다. 결과가 RESOLVED이면 종료 코드 0이다. 네트워크·인증 오류는 호출 실패로 전파한다. 연결 결과와 자연어 해석 정확도는 별도 검증 대상이다.

## 호출 흐름

`resolve(request, interpreter)`는 네 YAML 사전 전체를 시스템 프롬프트에 넣고 요청을 별도의 JSON 메시지로 전달한다. 호출자가 주입한 해석기가 Pydantic 결과를 반환하면 코드는 대상 일치, 지표·조회 항목·집계 기준·규칙 ID 및 상태별 필드를 검사한다. Claude 경로는 SDK의 `messages.parse(output_format=SemanticResult)`를 사용한다.

| 입출력 | 필드와 의미 |
| --- | --- |
| SemanticRequest | 질문, 가명 대상 ID, 데이터 기준월(YYYY-MM), 선택적 이전 IR. 세션 이력의 조회·저장은 호출 측이 맡는다. |
| QueryIR v0 | 대상, 역할, 지표 ID 목록, 조회 항목, 기간·날짜 기준, 그룹 기준. 물리 SQL 실행 전의 논리 표현이다. |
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

## 팀 논의와 후속 작업

- 백엔드·LangGraph와 대상 및 기준월의 출처, 이전 IR 전달 시점, 재질문 처리를 합의한다.
- NL2SQL·결과 검증 담당과 역할·지표·집계 단위, 기간 기준, 허용 ID 및 실행 전 검증 책임을 맞춘다. RESOLVED는 질의 의미가 결정된 상태다.
- 데이터 담당과 매핑 후보를 검토한 뒤 카탈로그의 배포·외부 전송 범위를 승인받는다. 승인 후 합성 평가 질문으로 상태 분류와 IR 정확도를 측정한다.
