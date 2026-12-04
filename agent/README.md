# nl2sql_core

보험사기 조사 지원 도구(insurance-agent)에서 조사에 필요한 DB 정보를 NL2SQL로 제공하는 코어 모듈이다. 팀 저장소의 `agent/` 영역에 있다. 아래 명령은 모두 `agent/` 디렉터리에서 실행한다.

보험회사 담당자의 자연어 질문을 검증된 SQL 조회로 답하는 NL2SQL 코어 모듈 PoC.

## 개발 환경 준비

```bash
cd agent
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ../common   # 공용 계약 패키지(insurance_common)를 먼저 설치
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
pytest -m db              # 계정 권한 통합 테스트 (DB가 꺼져 있으면 skip)
```

원본 CSV 8개(`data/raw/`)를 전처리 CSV 10개(`data/processed/`)로 바꾼다. 원본은 수정하지 않고 같은 원본이면
결과가 바이트까지 같다. 검사를 통과해야만 이전 결과와 바뀐다. 변환 내용은 저장소 `docs/preprocessing.md`.

```bash
python -m nl2sql_core.data.preprocess    # --raw, --out 으로 폴더를 바꿀 수 있다
```

보험 테이블 10개 만들기 (public 스키마, 한 번만. 이미 있으면 오류가 나고 아무것도 바뀌지 않는다):

```bash
python -m nl2sql_core.data.ddl    # sql/001_insurance_tables.sql 적용
```

전처리한 CSV 10개를 테이블 10개에 적재한다 (관리자 계정, 한 트랜잭션). 파일의 해시·헤더와 `manifest.json`의
합계·건수를 확인하고, 적재한 내용이 파일과 같은지 다시 확인한 뒤에만 커밋한다. 하나라도 틀리면 DB에 아무것도
남지 않는다. 테이블은 위 DDL로 미리 만들어 둔다. 적재가 끝나면 `ANALYZE`를 실행한다.

```bash
python -m nl2sql_core.data.load             # --processed 로 폴더를 바꿀 수 있다 (기본 data/processed)
python -m nl2sql_core.data.load --replace   # 데이터가 있어도 같은 트랜잭션에서 비우고 다시 적재
```

`--replace` 없이 테이블에 데이터가 하나라도 있으면 아무것도 바꾸지 않고 멈춘다. `--replace`로 하는 교체도
검사에 실패하면 이전 데이터가 그대로 남는다. 오류 메시지에는 테이블 이름과 오류 종류만 나오고 데이터 값은 나오지 않는다.

정답을 아는 테스트 사례는 `tests/scenarios.py`에 있다.

작업이 끝나면 DB를 끈다. 데이터는 이름 있는 볼륨 `pgdata`에 남으므로 `stop`/`down` 후 다시 켜도 유지된다.

```bash
docker compose stop       # 끄기 (데이터 유지)
```

> **경고:** `docker compose down -v` 는 볼륨까지 지워서 적재한 데이터가 전부 사라진다.
> init 스크립트는 볼륨이 비어 있을 때만 실행되므로, `agent/.env` 의 계정 정보를 바꿨다면
> 볼륨을 지우고 다시 띄우거나 직접 `ALTER ROLE` 로 맞춰야 한다.

## 폴더 구조

시맨틱 레이어, 질의 파이프라인(LLM·LangGraph), API, 평가는 다른 팀원 담당이라 이 모듈에 두지 않는다.

| 경로 | 역할 |
|---|---|
| `src/nl2sql_core/contracts/` | Query IR 사본, 그리고 공용 패키지(insurance_common)의 상태·결과·범위 재export. 엔진 성공은 EXECUTED, 오류는 예외 |
| `src/nl2sql_core/engine/` | 컴파일러, 사전 검사, 실행기, 결과 검증 |
| `src/nl2sql_core/data/` | 테이블 정의, 전처리, DDL 적용, 적재기 |
| `sql/` | DDL |
| `docker/` | Docker 설정 |
| `tests/` | pytest 테스트 (`db` 마커: PostgreSQL 필요) |
