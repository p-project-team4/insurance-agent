# Phase 6 — Semantic Context · 데이터 범위 단일 권위 · 정책 통합 요약

## 1. 아키텍처 핵심 구조

1. **카탈로그 근거 기반 문맥 해석 (`semantic_layer`)**
   - `CatalogGrounding`이 보험 카탈로그(`metrics.yaml`, `dimensions.yaml`, `rules.yaml`)에서 지표·차원·시간 기준 참조와 한글 표시명을 추출한다.
   - `ContextResolver`가 직전 확정 조회(`previous_ir`, `SlotOrigin`) 및 미결 상태(`PendingClarification`, `IntentConditions`)를 병합하고, Judge `RETRY`/`CLARIFY` 시 분쟁 슬롯만 선택 무효화한다(`EXTRA_CONDITION` 시 확정 `metrics` 보존).
   - Wire 경계(`claude.py`, `wire.py`)에서 권위 메타데이터와 의미상 일치하는 중복 필드(`year`/`month`/`range`/`all_available`)만 정규화하고, 모순·신규 조건·메타 부재는 즉시 거부(`ValidationError` → `RETRY`)한다.

2. **상대 기간 및 데이터 범위 단일 권위 계약 (`agent` ↔ `backend` ↔ `semantic_layer`)**
   - 상대 기간 기준 단일화: `올해·작년·이번 달`은 현재 날짜(`today`), `최근 N개월`은 데이터 기준월(`data_reference_month`), `전체 기간`(`all_available`)은 신뢰 가능한 가용 범위 메타데이터만 사용한다.
   - 실제 DB 엔진 연결 시 `nl2sql_core.engine.data_ranges()`가 단일 `REPEATABLE READ, READ ONLY` 스냅샷에서 허용 기간 컬럼(`accd_dt`, `pmnt.pmnt_dt`, `pmntdtl.pmnt_dt`)을 캐시 없이 조회(`#35`)한다.
   - `RuleScopeChecker`(해석 전 합집합 envelope, 해석 후 소스별 범위)와 `SemanticLayerInterpreter`(`SemanticRequest.data_ranges`, `exclude=True`로 외부 LLM 미전송)가 턴 로컬 `db_data_ranges`를 공유한다.
   - `nodes.py:engine`은 실행 트랜잭션 스냅샷의 `EngineResult.scope`·`applied_rules`만을 최종 근거로 채택하고 사전 부분 집계 정보를 제거하여 요청 기간·가용 범위·실제 반영 기간·집계 수치의 일치성을 보장한다. DB 장애 시에는 설정값 추측 없이 `EngineError`를 전파한다.

3. **외부 전송 안전성 및 화면 표시 (`backend` · `frontend`)**
   - Interpreter와 Judge 모두 비미결·미결 전 턴에서 대상자 ID를 상시 마스킹(`redact_target_mentions`)하고, `subject`·`data_ranges` 제외 화이트리스트 및 교차 대상/PII fail-closed를 강제한다.
   - `frontend/semantic.py`의 멱등 `escape_markdown_tilde()`가 Streamlit GFM의 물결표(`~...~`) 취소선(`<del>`) 오파싱을 방지한다.

## 2. 검증 요약

- **자동화 테스트**: 전 모듈 **1,812 passed, 0 failed, 0 skipped** (`semantic_layer` 537, `backend` 478, `common` 11, `frontend` 64, `agent` 단위 405, `agent` PostgreSQL 16 통합 230, `evaluation` 87 — 총 1,812건에 DB 통합 230건 포함).
- **Gold SQL 및 범위 매트릭스 (격리 합성 PostgreSQL 16, 읽기 전용 계정)**: `eval-v1.yaml` Gold SQL **15/15 (100%)**, Backend vs DB 범위 불일치 매트릭스 **21/21 (100%)**.
- **최종 라이브 스모크 (`claude-haiku-4-5` B2, `15/16` 호출)**: 외부 전송 마스킹 **15/15 (100%)**, 정상 조회 완료 **5/6**, 실행된 `ANSWER`의 Gold SQL 수치 일치 **5/5 (100%)**, False ANSWER **0건**, Headless Chrome DOM 취소선 **0건**.

## 3. 운영 경계 및 후속 과제

- **운영 배포 차단 (`#43`, `NO-GO` 유지)**: 실제 담당자 인증 및 배정 대상자 권한(`TargetScopeResolver`) 구현 전까지 실데이터 연결 및 운영 배포를 금지한다.
- **후속 검토**: 좁은 `previous_ir` 이후 `"전체 기간"` 전환 시 Judge의 `available_range` 미수신 오탐(`NEW-P2-JUDGE-ALL-AVAILABLE`, 안전 `CLARIFY` 종결)은 `#72`/`#28` Judge 트랙에서 후속 보강한다.
