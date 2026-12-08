# Semantic Layer 연동

`resolve(request, interpreter)`는 호출당 한 번 해석한다. 업무용 카탈로그가 기본이다. Python이 요청 대상과 이전 IR을 대조한 뒤 해석기를 부르고, 정규화와 검증을 통과한 IR을 반환한다.

```python
from semantic_layer import SemanticRequest, resolve
from semantic_layer.intent import InterpretedIntent

def fixture(prompt, request_json):
    return InterpretedIntent(
        status="RESOLVED", metrics=["claim_count"],
        time_expression={"kind": "recent_months", "value": 6},
    )

result = resolve(SemanticRequest(question="최근 반년의 청구 건수는?", target_id="101"), fixture)
assert result.query_ir.period.start == "2020-01"
```

## 요청과 시간

호출자는 권한을 확인한 대상의 `target_id`와 질문을 전달한다. 보험 업무 대상은 Compiler가 처리하는 십진 숫자 문자열이다. `previous_ir`는 같은 대상에 대해 이전 대화에서 성공한 조회다. `attempted_ir`는 이번 턴 직전의 실패 IR이며 IR 구성 전에 실패하면 비어 있다. `feedback`은 이번 턴의 수정 근거 목록이다. 두 IR 모두 호출 전 대상 일치 검사를 받는다.

업무용 번들에서 Python은 질문의 `102번 대상자`, `조사 대상자 102`, `대상자 번호 102`, `가명 ID: 102`처럼 라벨이 붙은 ASCII 숫자 ID를 선택 대상과 대조한다. 선행 0은 숫자값 비교에서 무시한다. 일치하는 표기는 `선택한 조사 대상`으로 바꾸고, 불일치하면 Interpreter 호출 전에 `BLOCK`한다. ID 없이 대상 변경만 요청하는 표현은 `CLARIFY`로 화면에서 대상을 지정하도록 안내한다. 단독 숫자, 이름, 별칭, 라벨 없는 ID 나열은 로컬에서 식별하지 않는다. 기간·금액·사고번호의 숫자는 대상 라벨 없이 대상 ID로 해석하지 않는다.

해석기는 시스템 프롬프트와 요청 JSON을 받아 내부 `InterpretedIntent`를 반환한다. 계승할 필드는 `inherit`로 지정한다. 이전 기간의 양 끝은 `time_expression.kind=inherit`, 이전 기간 기준까지 유지하려면 `inherit`에 `time_dimension`도 포함한다. Python은 명시한 기간을 그대로 유지한다. 최근 N개월에는 `data_reference_month`(기본 2020-06)를 포함한다. 올해와 작년은 달력 연도 전체, 이번 달은 현재 월이다. 테스트는 `resolve(..., today=date(...))`로 날짜를 고정한다. 기간이 없으면 재질문한다.

성공 조회에서 역할만 바꾸는 후속 질문은 이전 지표, 표시 항목, 그룹, 기간과 기간 기준을 계승한다. 그룹 없는 전체 합계를 명시하면 표시 항목과 그룹을 계승하지 않는다.

같은 세션·대상의 `CLARIFY` 뒤에는 Backend가 다음 `SemanticRequest.pending_clarification`에 원 질문, 최신 확인 문장과 선택지, 앞선 확인 응답, 부분 조건을 전달한다. 이때 `previous_ir`는 비운다. 자유 응답에 대해 해석기는 `pending_action`으로 계속·새 질문·취소를 구분한다. 해석기가 제시한 `changed_conditions`는 변경 후보다. 확인 응답에 적힌 연도·월·범위를 우선하고, 기간 변경의 근거가 모호하면 다시 묻는다. 독립 질문으로 전환하면 체크포인트의 미결 상태를 비운 뒤 새 해석을 시작한다.

미결 확인에 답할 때 해석기는 `inherit=[]`로 두고 새 응답의 조건을 전달한다. Python이 원 질문에서 확인된 조건을 유지하고 사용자가 명시한 추가·정정 조건을 병합한다. 명시값이 체크포인트 확정값과 정확히 일치하는 경우에는 중복 계승 표시를 빼고 명시값을 병합에 사용한다. 같은 필드의 변경 표시가 있어도 이 일치 비교는 적용된다. 참조한 역할·시간 기준이 미지정이면 기존 역할 범위와 지표의 기본 시간 기준을 적용한다. 근거가 필요한 조건을 찾을 수 없으면 재질문한다.

일반 후속 질문의 `inherit`는 같은 대상의 마지막 성공 IR을 참조한다. `RESOLVED` 출력에 명시값이 중복되면 순서를 포함한 값이 정확히 일치하는 경우에만 명시값을 비우고 계승 표시를 유지한다. 이전 값이 없거나 명시값과 다르면 각각 원인에 맞는 수정 지침으로 재해석한다. 일반 후속 질문에서 같은 조건을 변경과 계승에 함께 표시하거나 기간 변경과 `time_expression.kind=inherit`를 함께 쓰면 재해석한다. 기간 변경과 `time_dimension` 계승은 함께 지정할 수 있다. `pending_action`은 서버에 미결 문맥이 있을 때만 전환에 사용한다.

해석기가 문맥 없이 생성한 `InterpretedIntent`는 상태와 필드 구조를 검증한 후보다. `resolve`는 조건을 병합하기 전에 모든 반환 형태에 서버의 미결 조건, 이전 성공 IR 또는 참조 부재를 적용해 계승을 검증한다. 일반 후속 `CLARIFY`에서 이전 IR을 복사할 때는 변경 표시가 없어도 명시값과 계승값이 다르면 재해석한다. 정확히 반복된 명시값에도 기존 사용자 발화 근거 검사를 적용한다.

## 결과 처리

| 상태 | 호출자 동작 |
| --- | --- |
| RESOLVED | 공용 QueryIR을 다음 단계로 전달한다. |
| CLARIFY | clarification과 clarify_options를 사용자에게 전달하고 pending_conditions를 미결 상태에 보존한다. requires_input이면 단순 동의에는 같은 질문을 다시 표시한다. |
| BLOCK / ABSTAIN | reason을 전달하고 조회를 중단한다. 대상 변경은 BLOCK, 명확한 미지원 조건은 ABSTAIN이다. |
| RETRY | reason과 선택적 attempted_ir로 같은 질문을 재해석한다. Graph가 Semantic·Engine·결과 검증에 걸쳐 최초 시도 이후 최대 두 번 재시도한다. |

`applied_rules`는 호환용 목록이다. `semantic_rules`는 모델이 참고했다고 보고한 의미 규칙, `default_rules`는 실제 적용한 기본값, `constraint_rules`는 통과한 검사다. `time_basis`에는 사용자 지정, 계승, 데이터 기준월 또는 현재 날짜를 기록한다. Backend는 구조화된 근거를 `evidence.semantic`에 담는다. 재시도 시작 시 이전 표·SQL·답변을 비운다. 성공한 턴만 다음 대화의 previous_ir를 갱신한다.

Backend의 `QueryInterpreter.interpret` 포트는 최초 시도에 `attempted_ir=None`을 전달한다. 미결 확인을 처리하는 구현체는 추가 키워드 `pending_clarification`을 받는다. 이 객체에는 실행 가능한 IR이 없다. Judge의 선택 입력 `confirmed_context`는 원 질문과 실제로 선택·확인한 내용 및 정정을 순서대로 담는다. 대상 표기는 정리하고 후보 IR은 별도 필드에 전달한다.

## 패키지와 외부 호출

표준 import는 `from insurance_common import QueryIR, Period, Month`다. 기존 Semantic Layer와 Engine의 모델 import도 같은 클래스를 가리킨다. 세 소비 패키지에는 `insurance_common>=0.2.0`이 필요하다. 저장소에서 editable로 설치할 때는 같은 체크아웃의 `common/`을 함께 설치한다. 공용 Period에는 contract_start_month가 남아 있고 업무용 Validator에서 지원 여부를 확인한다.

합성 데모는 `catalog_dir=BUNDLED_CATALOG`를 지정한다. Claude는 승인된 두 번들의 경로와 프롬프트를 대조한다. 모의 데이터만 사용하는 실행 환경에서 호출자가 `claude_interpreter(model, mock_data_only=True)`로 구성하면 질문과 후속 문맥, 재시도 피드백을 동적으로 전달한다. 대상 일치 검사 후 대상 ID를 제외하며 SQL·결과 행·전체 대화 이력은 전송 필드에 없다. 자유 입력과 피드백의 출처는 호출자가 보장해야 한다. 실제 개인정보, 비공개 기관 자료, 물리 매핑을 입력할 수 있는 환경에서는 이 모드를 사용하지 않는다. 이메일·휴대전화·주민번호 형태는 전송 전에 추가로 차단한다.

Claude 응답은 종료 사유를 먼저 확인한다. 거절과 토큰 한도에 걸린 응답은 `ABSTAIN`으로 끝난다. 정상 종료된 응답은 DTO의 구조를 먼저 검사하고 중복을 정규화한 뒤 내부 해석과 카탈로그를 검증한다. 단일 월에서 유효한 `month`를 반복한 `start`와 `end`는 `year`와 `value`가 0일 때만 비운다. 출력 검증 오류는 `RETRY`로 처리하며, 다음 해석에는 허용된 필드명·오류 코드·고정된 수정 지침을 전달한다.

## 담당자별 통합 확인 사항

| 담당 | 확인 사항 |
| --- | --- |
| Engine | 실제 0원·빈 집합·`SUM NULL`의 구분을 확인한다. 부분 기간의 제공 범위와 누락 범위를 Backend에 전달할 계약을 확인한다. |
| Backend | **시연 우선.** 조회 조건을 “바꿔 줘”라는 후속 질문이 쓰기 요청으로 차단되는 Guard 동작을 확인한다. 정적 범위 검사·Engine 범위 판단의 책임과 취소·단독 동의 응답의 사유 코드를 검토한다. |
| Judge | Logical Catalog와 공용 IR로 질의의 의미를 검증하고, 오류가 있으면 실패 IR과 수정 근거를 기존 재해석 계약으로 전달하는 방식을 확인한다. |
| Frontend | **시연 우선.** 화면의 기본 가명 ID와 업무용 숫자 대상의 매핑·입력 안내를 Backend와 확인한다. `evidence.semantic`의 기간 기준과 규칙 종류를 조사 화면에 표시할 범위를 정한다. |
