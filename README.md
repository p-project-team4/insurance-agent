# insurance-agent

보험사기 조사 담당자의 자료 검토와 조사 업무를 돕는 AI 기반 조사 지원 도구입니다. 프론트엔드, 백엔드, AI Agent를 하나의 비공개 저장소에서 관리합니다.

## 저장소 구조

| 경로 | 담당 영역 |
| --- | --- |
| `frontend/` | 사용자 화면 |
| `backend/` | 서버 애플리케이션 |
| `agent/` | AI Agent |
| [`semantic_layer/`](semantic_layer/README.md) | 조사 질문을 공용 Query IR로 해석하는 독립 패키지 |

기술 스택의 세부 버전과 모듈 간 입출력 형식은 팀 합의 후 정합니다.

## Git 협업 규칙

- `main`은 안정 버전과 최종 제출용입니다. `develop`은 기본 브랜치이자 개발 및 통합 브랜치입니다.
- 작업 전에 Feature, Bug, Chore 이슈 중 하나를 만들고 담당자를 지정합니다. 기본 유형 라벨은 각각 `enhancement`, `bug`, `chore`입니다. 관련 영역에 따라 `frontend`, `backend`, `agent` 라벨을 추가합니다.
- 최신 `develop`에서 이슈 하나당 브랜치 하나를 만듭니다. 브랜치 이름은 `feature/12-search`, `fix/34-login`, `chore/56-docs`처럼 유형과 이슈 번호를 포함합니다.
- 작업 브랜치에서 `develop`으로 PR을 엽니다. 이슈를 완료하는 PR 본문에는 `Closes #12`를 적고, 후속 작업이 남으면 `Refs #12`를 사용합니다. `develop`에 머지되면 `Closes`로 연결한 이슈가 자동으로 닫힙니다. `main` 대상 PR에는 관련 이슈를 참조로 남깁니다.
- 팀원 한 명 이상의 승인 후 작업 PR을 **Squash and merge**합니다. 머지된 작업 브랜치는 GitHub가 자동 삭제합니다. 안정 버전은 `develop`에서 `main`으로 PR을 열고 **Create a merge commit**으로 반영합니다.
- `main`과 `develop`에 직접 푸시하거나 강제 푸시하지 않습니다. 현재 조직의 GitHub Free 요금제에서는 비공개 저장소의 브랜치 보호를 적용할 수 없어 팀 규칙으로 운영합니다. GitHub Team 이상으로 변경하면 **Settings → Branches → Add branch protection rule**에서 두 브랜치에 각각 PR과 승인 1건을 요구하도록 설정하고, 관리자에게도 규칙을 적용합니다. [GitHub 브랜치 보호 문서](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/managing-a-branch-protection-rule)

## 비밀값 및 데이터

- API 키, 토큰, 자격 증명, 실제 환경변수는 로컬 환경이나 `.env`에서 관리합니다. `.env.example`에는 변수명과 예시 값만 적습니다.
- 원본 데이터셋과 로컬 DB 덤프는 저장소 밖에 보관하거나 `.gitignore`에 지정된 `data/raw/`, `datasets/`, `dumps/` 등의 경로를 사용합니다. 이슈, PR, 첨부파일에도 보험 청구나 조사에 쓰인 실제 자료와 개인정보를 올리지 않습니다.
- 커밋 전 `git diff --cached`로 스테이징한 파일과 내용을 확인합니다. `.gitignore`는 이미 추적된 파일에는 적용되지 않습니다.

## Discord PR 알림 설정

1. Discord에서 **서버 설정 → 연동 → 웹후크 → 새 웹후크**를 열고 팀원만 볼 수 있는 채널을 선택한 뒤 웹후크 URL을 복사합니다.
2. GitHub 저장소에서 **Settings → Webhooks → Add webhook**을 엽니다. 복사한 URL 끝에 `/github`를 붙여 **Payload URL**에 입력하고 **Content type**은 `application/json`으로 지정합니다.
3. **Let me select individual events**에서 **Pull requests**만 선택합니다. **Active**를 체크한 상태로 **Add webhook**을 누릅니다.
4. 테스트 PR을 열고 Discord 알림을 확인합니다. 알림이 없으면 GitHub의 웹후크 **Recent Deliveries**에서 해당 `pull_request` 이벤트의 응답을 확인합니다.

웹후크 URL은 GitHub의 **Payload URL** 설정에만 입력합니다. 코드, 커밋, 이슈, PR, 채팅에는 공유하지 않습니다. [Discord 웹후크 설정 문서](https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks) · [GitHub 웹후크 설정 문서](https://docs.github.com/en/webhooks/using-webhooks/creating-webhooks)
