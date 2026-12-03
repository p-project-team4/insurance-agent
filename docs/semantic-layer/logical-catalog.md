# Typed Logical Catalog · Phase 1

Semantic Layer는 YAML로 조회 의도의 논리 정의를 관리한다. `load_catalog()`는 네 파일을 하나의 `LogicalCatalog`로 검증한다. `resolve()`는 검증을 통과한 정의로 해석기 프롬프트를 만든다. 호출 및 Query IR 형식은 [연동 가이드](../integration/semantic-layer.md)를 참조한다.

## 파일과 스키마

Catalog 디렉터리에 `entities.yaml`, `metrics.yaml`, `dimensions.yaml`, `rules.yaml`을 둔다. 각 파일의 최상위는 ID를 키로 하는 비어 있지 않은 사전이다. ID는 `^[a-z][a-z0-9_]*$` 형식을 사용한다. 항목의 `id`를 생략하면 키가 들어가고, 명시할 때는 키와 일치해야 한다.

모든 항목에 `name`, `description`, `status`가 필요하다. `sources`는 선택적인 출처 문자열 목록이다. Entity, Metric, Dimension은 선택적으로 `synonyms`와 `rule_refs`를 갖는다. 생략한 목록은 빈 목록으로 처리한다. 텍스트 필드는 양끝 공백을 제거하고 빈 문자열을 거절한다.

| 파일 | 항목별 필드 |
| --- | --- |
| `entities.yaml` | `grain.description`은 논리적으로 한 건의 단위를 설명하고 `grain.identity`는 그 건을 식별하는 속성 ID를 순서대로 담는다. `attributes`는 속성 ID와 `type`을 정의한다. 타입은 `string`, `integer`, `number`, `boolean`, `date`, `month`다. `relationships`는 선택적 목록이며 각 항목의 `target_entity`에 Entity ID를 적는다. |
| `metrics.yaml` | `entity`, `unit`, `null_policy`, `calculation`이 필수다. `null_policy`는 `ignore`, `zero`, `propagate` 중 하나다. 선택적인 `default_time_dimension`, `allowed_filters`, `allowed_group_by`에는 Dimension ID를 사용한다. |
| `dimensions.yaml` | `entity`, `type`, `groupable`, `type_params`가 필수다. 선택적인 `allowed_operators`에는 `eq`, `ne`, `lt`, `lte`, `gt`, `gte`, `in`, `not_in`, `between`을 지정할 수 있다. |
| `rules.yaml` | `type`, `scope`, `stage`, `executor`, `params`가 필수다. `scope`에는 `entities`, `metrics`, `dimensions` ID 목록을 필요한 만큼 지정한다. 개별 목록을 모두 생략할 때는 `scope: {}`를 쓴다. |

| Metric의 `calculation` | 필드 |
| --- | --- |
| `kind: aggregate`, `operation: count_rows` | 논리 단위의 건수를 선언한다. |
| `kind: aggregate`, 속성 집계 | `operation`은 `count`, `count_distinct`, `sum`, `avg`, `min`, `max` 중 하나이며 `attribute`가 필요하다. |
| `kind: derived`, `operation: ratio` | `numerator`와 `denominator`에 Metric ID를 쓰고 `on_zero_denominator`에 `"null"`, `zero`, `error` 중 하나를 쓴다. `"null"`은 YAML의 null 값으로 파싱되지 않도록 따옴표를 붙인다. |

두 Aggregate 형식 모두 선택적인 `conditions`를 지원한다. 각 조건은 `attribute`, 비교 `operator`(`eq`, `ne`, `lt`, `lte`, `gt`, `gte`), 문자열·정수·실수·불리언 중 하나인 `value`를 갖는다.

| Dimension의 `type` | `type_params` |
| --- | --- |
| `time` | `precision`과 비어 있지 않은 `aggregation_grains` 목록. 시간 단위는 `hour`, `day`, `month`, `quarter`, `year`다. |
| `categorical` | `values`에 비어 있지 않은 범주 ID 사전을 둔다. 각 범주에 `name`을 적고 선택적으로 `synonyms`를 둔다. |
| `identifier` | `components`에 식별자 구성요소를 논리 속성 ID로 순서대로 적는다. |

| Rule의 `type` | `stage` | `executor` | `params` |
| --- | --- | --- | --- |
| `semantic` | `interpretation` | `llm` | `instruction` 문자열 |
| `default` | `normalization` | `python` | `time_dimension`에 Time Dimension ID |
| `constraint` | `validation` | `python` | `check`에 `subject_matches_target` 또는 `period_required` |

## YAML 작성 예시

아래 네 파일을 같은 디렉터리에 두면 하나의 합성 Catalog로 로딩할 수 있다. 기본 예시에서 복합 식별자나 파생 지표를 확장할 때는 위 필드 정의와 [Catalog 모델 테스트](../../semantic_layer/tests/test_catalog_models.py)를 참조한다.

**`entities.yaml`**

```yaml
demo_event:
  name: 합성 사고
  description: 데모에서 세는 가상의 사건
  status: active
  grain:
    description: 가상의 사건 한 건
    identity: [event_id]
  attributes:
    event_id: {type: string}
  rule_refs: [demo_scope]
```

**`metrics.yaml`**

```yaml
demo_count:
  name: 합성 사고 건수
  description: 지정 대상에 해당하는 가상 사건의 건수
  status: active
  entity: demo_event
  calculation: {kind: aggregate, operation: count_rows}
  unit: 건
  default_time_dimension: demo_month
  allowed_filters: [demo_month]
  allowed_group_by: [demo_month]
  null_policy: ignore
```

**`dimensions.yaml`**

```yaml
demo_month:
  name: 합성 사고의 발생 월
  description: 가상의 사건이 발생한 달
  status: active
  entity: demo_event
  type: time
  type_params: {precision: month, aggregation_grains: [month]}
  allowed_operators: [eq, between]
  groupable: true
```

**`rules.yaml`**

```yaml
demo_scope:
  name: 합성 조회 대상 범위
  description: 요청한 가명 대상의 합성 사건을 집계한다.
  status: active
  type: semantic
  scope: {entities: [demo_event]}
  stage: interpretation
  executor: llm
  params:
    instruction: 요청의 조사 대상을 조회 의도에 그대로 유지한다.
```

## 설계 결정과 참조 무결성

- **논리 ID로 참조한다.** YAML을 나누면 정의의 책임과 변경 범위를 파일별로 검토할 수 있다. 네 파일을 함께 검증하므로 작성 순서와 무관하게 참조를 해석할 수 있다. 복합 식별자의 구성 순서는 목록으로 유지한다.
- **구조와 참조를 차례로 검사한다.** `SafeLoader` 기반 로더가 중첩 구조를 포함한 YAML 중복 키를 거절한다. Pydantic은 엄격한 타입과 필드 집합을 검사하고 `kind`, `operation`, `type`에 맞는 모델을 선택한다. 이후 전체 모델을 순회하며 ID 일치와 아래 참조를 검사한다.
- **업무 정의의 검토 상태를 기록한다.** `draft`, `active`, `deprecated`는 정의의 수명 주기를 나타낸다. 세 상태 모두 프롬프트에 포함되며 실행 지원 여부는 후속 실행 단계에서 확인한다. 필터 사용 가능성과 그룹화 가능성은 각각 독립적으로 선언한다.
- **프롬프트를 재현 가능하게 만든다.** 출처 메타데이터인 `sources`를 제외하고 사전 키를 정렬해 직렬화한다. 식별자 구성요소 등 목록의 순서는 유지한다.

| 검사 대상 | 참조 검증 |
| --- | --- |
| Entity와 식별자 | Entity grain의 `identity`와 Identifier의 `components`는 비어 있지 않고 중복이 없어야 한다. 각 구성요소는 해당 Entity의 `attributes`에 있어야 한다. `relationships[].target_entity`는 등록된 Entity를 가리킨다. |
| Metric과 Dimension | `entity`는 등록된 Entity를 가리킨다. 집계의 `attribute`와 조건의 `attribute`는 Metric Entity의 속성이어야 한다. 허용 필터와 그룹 Dimension은 등록되어 있어야 하고, 그룹 Dimension은 `groupable: true`여야 한다. 기본 시간 차원은 Time Dimension이어야 한다. |
| 파생 지표 | 분자·분모 Metric ID가 등록되어 있어야 한다. `TopologicalSorter`가 자기 참조를 포함한 순환 의존성을 검사한다. |
| Rule | `rule_refs`는 Rule ID를, `scope`는 각 종류에 맞는 Catalog ID를 참조한다. Default Rule의 `params.time_dimension`은 Time Dimension이어야 한다. |

파일 오류, YAML 파싱 오류, 모델 검증 오류는 해석기 호출 전에 호출자에게 전달된다. 모델의 참조 오류에는 잘못된 ID와 필드 경로가 포함된다. 이전 IR의 대상이 달라 `BLOCK`되는 요청은 Catalog를 읽기 전에 반환한다. 해석 결과의 ID 검증과 상태별 처리는 [연동 가이드](../integration/semantic-layer.md#query-ir과-결과)를 참조한다.

## 보안 정책과 구현 범위

- 저장소에는 공유 가능한 합성 YAML만 포함한다. 기관 자료, 업무 Catalog, 원본 데이터, 물리 DB 매핑 자료와 자격 증명은 조직에서 승인한 보관소에서 관리한다. 업무 Catalog를 사용하는 경우 승인된 경로를 `resolve(request, offline_interpreter, catalog_dir=...)`에 넘기고 오프라인 해석기를 사용한다.
- Claude 어댑터는 정규화된 번들 디렉터리 경로와 번들에서 생성한 프롬프트의 정확한 일치를 검사한다. 번들 디렉터리나 YAML 파일의 심볼릭 링크, 별도 디렉터리에 둔 동일한 YAML 사본, 변경된 프롬프트는 SDK 호출 전에 거절된다. 이 검사는 번들 설치본의 무결성을 전제로 한다. 호출자가 질문, 가명 ID, 이전 IR을 포함한 요청 JSON 전체의 외부 공유 적합성을 확인해야 한다.
- Phase 1은 논리 선언과 참조를 검증한다. 관계에는 대상 Entity ID만 담으며 조인 키·조인 경로, 집계 및 비교 연산의 타입 호환성, Metric과 Dimension의 물리적 조합 가능성은 후속 실행 단계에서 검증해야 한다. 구조 검증 오류에는 입력 값이 포함될 수 있으므로 Catalog 오류 원문을 공유하기 전에 검토한다.
- Python Rule handler 실행, 요청별 허용 필터·그룹 조합과 Capability 검증, Physical Mapping, SQL 컴파일 및 권한 확인은 후속 범위다. `applied_rules`는 해석기가 참고했다고 보고한 등록 ID이며, `RESOLVED`는 조회 의도가 해석됐음을 뜻한다.

## 검증과 재현

저장소 루트에서 Python 3.12 가상 환경을 사용한다. Claude SDK나 API 키 없이 실행할 수 있다.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e './semantic_layer[test]' 'ruff==0.6.9'
python -m pytest -q semantic_layer/tests
python -m semantic_layer.demo
ruff check semantic_layer
ruff format --check semantic_layer
git diff --check
git diff --cached --check
```

테스트는 번들 로딩, Catalog 모델의 변형과 오류, 복합 식별자, 파생 지표 순환, 출처를 제외한 프롬프트의 재현성, 해석 결과 검증, Claude 전송 경계의 Mock 회귀를 확인한다. Mock 데모는 `RESOLVED`, `demo_count` 지표와 `demo_scope` 규칙을 출력한다.

| Phase 1 검증 항목 | 결과 |
| --- | --- |
| 전체 pytest | Semantic Layer 58, Backend 90, Frontend 23, Agent 274개 성공. Agent의 DB 통합 테스트 170개는 승인된 격리 DB 접속 정보가 없어 pytest가 건너뛰었다. |
| Mock 데모 | 성공. `RESOLVED`, `demo_count`, `demo_scope` 확인. |
| Semantic Layer Ruff lint·format 및 Git diff 공백 검사 | 성공. |
| 실제 Claude API smoke | 미실행. Claude 어댑터는 Mock Client로 검증했다. |

다른 모듈은 각 [Backend](../../backend/README.md), [Frontend](../../frontend/README.md), [Agent](../../agent/README.md)의 README에 따라 해당 디렉터리에서 pytest를 실행한다. 접속 정보 없이 Agent 검증을 재현하려면 추적 파일만 담은 임시 작업 사본에서 DB 환경변수 없이 실행한다. DB 권한 검증에는 승인된 격리 합성 DB가 필요하다.
