# nl2sql_core

보험사기 조사 지원 도구(insurance-agent)에서 조사에 필요한 DB 정보를 NL2SQL로 제공하는 코어 모듈이다. 팀 저장소의 `agent/` 영역에 있다. 아래 명령은 모두 `agent/` 디렉터리에서 실행한다.

보험회사 담당자의 자연어 질문을 검증된 SQL 조회로 답하는 NL2SQL 코어 모듈 PoC.

## 개발 환경 준비

```bash
cd agent
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

pre-commit 설정(`.pre-commit-config.yaml`)은 저장소 루트에 있다. 훅은 저장소 루트에서 설치한다
(`agent/.venv/bin/pre-commit install`). ruff는 `agent/pyproject.toml` 설정을 자동으로 찾는다.

## DB 실행

로컬 PostgreSQL 16을 Docker Compose로 띄운다. 계정은 두 개다.

| 계정 | 변수 | 용도 |
|---|---|---|
| 관리자 | `POSTGRES_ADMIN_USER` | DDL, 데이터 적재 |
| 읽기 전용 | `POSTGRES_READONLY_USER` | 서비스(NL2SQL 실행기) 조회. 쓰기와 DDL 불가 |

```bash
cp .env.example .env      # agent/.env 로 만들고 비밀번호 값을 채운다
docker compose up -d      # 첫 기동 때 docker/postgres/init/ 스크립트가 읽기 전용 계정을 만든다
docker compose ps         # STATUS 가 healthy 인지 확인
docker compose stop       # 끄기 (데이터 유지)
pytest -m db              # 계정 권한 통합 테스트 (DB가 꺼져 있으면 skip)
```

데이터는 이름 있는 볼륨 `pgdata`에 남으므로 `docker compose stop`/`down` 후 다시 켜도 유지된다.

> **경고:** `docker compose down -v` 는 볼륨까지 지워서 적재한 데이터가 전부 사라진다.
> init 스크립트는 볼륨이 비어 있을 때만 실행되므로, `agent/.env` 의 계정 정보를 바꿨다면
> 볼륨을 지우고 다시 띄우거나 직접 `ALTER ROLE` 로 맞춰야 한다.

## 폴더 구조

시맨틱 레이어, 질의 파이프라인(LLM·LangGraph), API, 평가는 다른 팀원 담당이라 이 모듈에 두지 않는다.

| 경로 | 역할 |
|---|---|
| `src/nl2sql_core/contracts/` | Query IR, 상태 코드, 실행기 반환 형식 (공동 계약) |
| `src/nl2sql_core/engine/` | 컴파일러, 사전 검사, 실행기, 결과 검증 |
| `src/nl2sql_core/data/` | DDL 적용, 합성 데이터, 적재기 |
| `sql/` | DDL |
| `docker/` | Docker 설정 |
| `tests/` | pytest 테스트 (`db` 마커: PostgreSQL 필요) |
