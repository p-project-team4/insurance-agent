# Semantic Layer 연동 가이드

## 책임과 파이프라인 위치

Semantic Layer는 현재 조사 질문과 선택적 이전 IR을 받아 조회 의도를 해석한다. 네 YAML 파일을 검증한 뒤 논리 정의로 프롬프트를 구성하고, 반환된 의도를 Query IR과 Catalog ID 기준으로 검사한다. 호출자는 요청 맥락과 권한을 관리하며, 조회 실행과 대외 응답을 책임지는 모듈을 연결한다.

예정된 연결 순서는 **Backend 또는 LangGraph의 요청 맥락 구성 → Semantic Layer의 해석 → 공동 계약으로 변환 → NL2SQL 컴파일·검증·실행 → API 응답 구성**이다. 현재 PR에서 구현된 구간은 독립 Python 패키지의 해석과 결과 검증이다. 연동 위치, 변환 책임, 상태 매핑은 팀 합의 대상이다.

## 호출 예시

Python 3.12 이상이 필요하다. 설치와 CLI 실행은 [모듈 README](../../semantic_layer/README.md)를 따른다. 호출 코드에서는 최종 결과를 확인할 수 있도록 두 해석기 모두 `resolve`를 거친다.

```python
from semantic_layer import SemanticRequest, resolve
from semantic_layer.demo import mock_interpreter

request = SemanticRequest(
    question="합성 사고 건수는?",
    target_id="demo-A",
    data_reference_month="2025-01",
)
result = resolve(request, mock_interpreter)
print(result.model_dump_json(indent=2))
```

실제 LLM 경로는 README의 Claude 추가 의존성과 로컬 `ANTHROPIC_API_KEY`가 필요하다. 아래 코드는 같은 합성 요청을 사용한다.

```python
from semantic_layer.claude import claude_interpreter

result = resolve(request, claude_interpreter("claude-haiku-4-5"))
```

`Interpreter`의 형태는 `(prompt: str, request_json: str) -> SemanticResult`다. Mock은 입력 대상에 맞춘 고정 IR을 반환한다. Claude는 모델 ID를 인자로 받고 구조화 응답을 파싱한다. 테스트에서는 `claude_interpreter(model, client=mock_client)`로 SDK 호출을 대체할 수 있다. 다른 모델 제공자도 같은 호출 규약을 구현해 주입할 수 있다.

## Typed Logical Catalog

`resolve()`는 기본으로 번들 합성 Catalog를 사용한다. 오프라인 해석기에 승인된 별도 Catalog를 연결할 때는 `catalog_dir`를 지정한다. YAML 형식, 참조 검증, Claude 사용 시의 데이터 경계는 [Typed Logical Catalog 설계](../semantic-layer/logical-catalog.md)를 참조한다.

## 요청과 이전 맥락

| 필드 | 현재 동작 |
| --- | --- |
| `question` | 필수 문자열. 모델은 최소 길이 1을 검사한다. |
| `target_id` | 필수 가명 대상 문자열. 최소 길이 1이며 반환 IR의 `subject`와 값이 정확히 일치해야 한다. |
| `data_reference_month` | 필수 `YYYY-MM` 문자열. 상대 기간 해석의 기준월이며, 조회 기간은 IR의 별도 필드에 표현한다. |
| `previous_ir` | 선택적 `QueryIR`, 기본값 `null`. 대상이 현재 `target_id`와 다르면 해석기 호출 전에 `BLOCK`한다. |

호출자가 세션 이력을 조회하고 같은 대상에 대해 확인된 이전 IR만 전달한다. 모델에는 세션 ID 필드가 없다. 이전 IR은 해석 맥락으로 사용되며 실행 권한이나 조회 범위를 부여하지 않는다. 모델은 정의 외 필드를 거부한다.

## Query IR과 결과

위 Mock 호출의 반환 예시다.

```json
{
  "status": "RESOLVED",
  "query_ir": {
    "subject": "demo-A",
    "role": null,
    "metrics": ["demo_count"],
    "dimensions": [],
    "period": null,
    "group_by": []
  },
  "applied_rules": ["demo_scope"],
  "clarification": null,
  "reason": null
}
```

| IR 필드 | 형식과 의미 |
| --- | --- |
| `subject` | 요청 대상 ID. 카탈로그의 `entities` ID는 사건 유형을 정의한다. |
| `role` | `insured`, `victim` 또는 `null`. |
| `metrics` | 요청한 지표의 카탈로그 ID 목록. 기본값 `[]`. |
| `dimensions` | 결과에 표시할 항목의 카탈로그 ID 목록. 기본값 `[]`. |
| `period` | `null` 또는 `{"start":"2025-01","end":"2025-03","date_type":"accident_month"}`. 월은 `YYYY-MM`, 시작월은 종료월 이하여야 한다. 날짜 기준은 `accident_month`, `payment_month`, `contract_start_month` 중 하나다. |
| `group_by` | 집계를 나눌 기준의 목록. `dimensions`와 같은 카탈로그 사전에서 ID를 가져온다. 기본값 `[]`. |

`SemanticResult`는 상태, IR, 해석기가 참고했다고 보고한 규칙 ID 목록(`applied_rules`, 기본값 `[]`), 재질문 및 사유(각각 기본값 `null`)를 담는다. Python은 보고된 규칙 ID의 등록 여부를 검사한다. 규칙 실행 기록은 후속 작업이다. 아래 처리 방법은 연동 시 권장하는 분기다. 외부 응답으로 매핑하는 방식은 미합의다.

| 상태 | 현재 결과 보장 | 후속 모듈 처리 |
| --- | --- | --- |
| `RESOLVED` | `query_ir` 존재. 대상과 카탈로그 ID 검증 통과. | 현재는 IR을 검토할 수 있다. 연동 후에는 공동 계약 변환과 실행기 검증을 거쳐 컴파일 단계로 보낸다. |
| `CLARIFY` | IR은 `null`, `clarification`에 공백이 아닌 재질문이 있다. | 실행을 멈추고 사용자 답변으로 새 해석 요청을 구성한다. |
| `BLOCK` | IR은 `null`, `reason`이 있다. 대상 불일치도 이 경로에 해당한다. | 컴파일·조회 없이 중단하고 공개가 허용된 차단 안내를 제공한다. |
| `ABSTAIN` | IR은 `null`, `reason`이 있다. | 컴파일·조회 없이 보류 사유를 처리한다. |

`resolve`는 반환 IR의 대상이 다르면 `BLOCK`한다. 지표·조회 항목·그룹 ID가 카탈로그에 없거나 지표와 조회 항목이 모두 비어 있거나 규칙 ID가 미등록이면 `ABSTAIN`한다. Claude 어댑터는 구조화 응답의 Pydantic 검증 실패, `end_turn` 이외의 종료 또는 파싱 결과 부재를 `ABSTAIN`으로 처리한다. 인증·네트워크 오류와 Catalog 로딩·검증 오류는 호출자에게 전파된다.

## 연동 경계와 지원 범위

- **현재 코드가 보장하는 계약**은 이 문서에 명시한 Python 호출 방식과 로컬 검증이다. 요청·결과·IR은 이 패키지의 **임시 계약(DRAFT)**이며, 공동 Query IR이나 외부 API 계약으로 합의된 상태가 아니다. 외부 `/query`와 세션·상태 매핑은 별도 경계다.
- **Agent와 NL2SQL.** 지표·그룹의 ID 유효성은 확인하지만 실제 테이블·컬럼 매핑, 집계 단위, 권한, 허용 기간, SQL 안전성, 결과 타당성은 실행 단계에서 별도 검증해야 한다. `RESOLVED`는 조회 의도가 해석됐다는 신호다. 실행 결과를 보장하거나 외부 API의 `ANSWER`로 자동 변환하지 않는다.
- **후속 작업.** 공동 Query IR과 상태 매핑 및 변환 담당을 합의하고, 업무용 카탈로그의 정의·매핑·사용 범위를 검증한다. LangGraph에서 세션별 이전 IR 전달과 재질문 흐름을 연결한다. NL2SQL에서 IR 컴파일, 실행 전 정책 검사, 결과 검증을 연결한다.

근거 코드와 검증은 [Query IR과 결과 모델](../../semantic_layer/src/semantic_layer/models.py), [Logical Catalog 모델](../../semantic_layer/src/semantic_layer/catalog_models.py), [서비스](../../semantic_layer/src/semantic_layer/service.py), [Claude 어댑터](../../semantic_layer/src/semantic_layer/claude.py), [테스트](../../semantic_layer/tests/)를 참조한다.
