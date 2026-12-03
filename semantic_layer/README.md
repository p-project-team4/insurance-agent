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

## 상세 문서

- [Semantic Layer 연동 가이드](../docs/integration/semantic-layer.md)에서 호출 예시, 입출력 모델, 상태별 처리와 모듈 간 연동 범위를 확인할 수 있다.
- [Typed Logical Catalog 설계](../docs/semantic-layer/logical-catalog.md)에 YAML 스키마와 예시, 참조 검증, 데이터 경계와 테스트 재현 방법을 기록했다.
- [Claude 프롬프트 V0·V1 실험](../docs/experiments/semantic-layer-claude-v0-v1.md)에 실험 조건, 측정 결과, 재현 방법과 한계를 기록했다. `claude-haiku-4-5`로 실행한 합성 V1 smoke는 `RESOLVED`와 종료 코드 0을 반환했다.
