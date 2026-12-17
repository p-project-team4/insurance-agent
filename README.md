# 보험사기 조사 지원 AI Agent

**자연어 기반 데이터 분석을 통한 보험사기 조사 지원 AI Agent 개발**

가천대학교 AI P-실무프로젝트 · 한국신용정보원 기업 수요 제안 과제 · 5인 · 2026.09–12

보험정보를 분석하는 실무자가 SQL을 직접 작성하지 않고 자연어로 추가 데이터를 조회하고, 분석 근거를 확인하여 보험사에 전달할 회신 자료를 구성할 수 있도록 지원하는 AI Agent입니다.

[주요 기능](#주요-기능) · [시스템 아키텍처](#시스템-아키텍처) · [데이터 및 평가](#데이터-및-평가) · [로컬 실행](#로컬-실행) · [Team](#team)

![보험사기 조사 지원 워크벤치](docs/assets/workbench.jpg)

*실제 구현된 Streamlit 워크벤치의 Mock 응답 화면. 화면의 숫자와 날짜는 예시 값입니다.*

## 문제 정의 및 해결 방향

기업 멘토링을 통해 보험정보를 집중·분석하는 한국신용정보원 내부 분석가의 추가 분석 및 회신 업무를 중심으로 적용 모델을 구체화했습니다.

보험 데이터는 사고·계약·청구·지급 간 관계가 복잡합니다. 예를 들어 **"2019년에 발생한 사고에 지급된 보험금 합계는?"**이라는 질문에서 사고 발생월과 지급월을 혼동하면 실행 가능한 SQL이라도 다른 결과를 반환합니다.

**핵심 설계 — LLM의 추론과 데이터 조회 실행을 분리하고, 업무 의미를 명시적으로 정의하여 SQL 실행 전에 검증합니다.**

## 주요 기능

- **자연어 데이터 조회** — 조사 대상자의 사고·청구·지급 이력을 조회하고 표와 차트로 확인
- **모호성 처리 및 후속 질의** — 불명확한 조건은 재질문하고, 이전 조회 조건을 이어받아 추가 분석
- **근거 검증** — 조회 범위, 적용 지표·기간 기준, 처리 과정 및 검증 정보 확인
- **회신 자료 구성** — 분석가가 선택한 조회 결과와 근거를 Markdown 보고서 초안으로 생성

![분석 결과 및 회신 보고서 초안](docs/assets/report-draft.jpg)

*Mock 응답을 활용한 회신 초안 화면.*

## 시스템 아키텍처

```mermaid
flowchart TD
    U["Investigation Workbench<br/>자연어 질문 · 조사 대상 · 대화 맥락"] --> G["Guard & Scope<br/>대상 및 조회 범위 확인"]

    subgraph A["LangGraph · Agent Orchestration"]
        G --> S["Semantic Layer<br/>업무 의미 해석"]
        S --> Q["QueryIR<br/>표준 조회 계획"]
        Q --> J{"LLM Judge<br/>의미 일치 검증"}
        J -->|PASS| E["NL2SQL Engine<br/>규칙 기반 SQL 컴파일 및 실행"]
        E --> V["Result Validator<br/>조회 결과 검증"]
        J -->|RETRY| S
        V -->|RETRY| S
    end

    C["Logical Catalog<br/>Entities · Metrics<br/>Dimensions · Rules"] -. 업무 정의 .-> S
    C -. 공통 판단 기준 .-> J
    E <-->|읽기 전용 조회| DB[("PostgreSQL")]
    G -. 차단 및 범위 제한 .-> X["CLARIFY / BLOCK / ABSTAIN"]
    S -. 재질문 및 미지원 조건 .-> X
    J -. 보류 및 재질문 .-> X
    V -->|검증 통과| O["조회 결과 · Evidence<br/>회신 보고서 초안"]
    X --> Y["사용자 안내 · 추가 조건 확인"]

    classDef io fill:#E8EEF7,stroke:#6986AC,color:#17365D,stroke-width:1px;
    classDef semantic fill:#DFEBDD,stroke:#68896B,color:#254D32,stroke-width:1.5px;
    classDef validate fill:#F5EAD6,stroke:#B58B48,color:#624716,stroke-width:1px;
    classDef engine fill:#E2E8F0,stroke:#64748B,color:#293A50,stroke-width:1px;
    classDef exception fill:#F3E4E4,stroke:#B57979,color:#763535,stroke-width:1px;
    class U,O,Y io;
    class C,S,Q semantic;
    class G,J,V validate;
    class E,DB engine;
    class X exception;
```

*업무 의미 정의(녹색), 검증(황색), 데이터 실행(회색)을 구분한 개념도입니다. 주요 정상 경로와 예외 분기만 표시했으며, 재해석은 제한된 횟수 내에서 수행합니다.*

### 핵심 기술

| 구성 요소 | 구현 방향 |
| --- | --- |
| [Semantic Layer](semantic_layer/README.md) | 보험 업무 지표·집계 단위·기간 기준·규칙을 YAML 기반 Typed Logical Catalog로 정의하고 자연어를 구조화 |
| [QueryIR & SQL Compiler](agent/README.md) | 해석한 업무 의미를 공용 조회 계획으로 표현하고 검증된 규칙으로 SQL 생성 및 읽기 전용 실행 |
| [Agent & Validation](backend/README.md) | LangGraph 기반 조건부 분기, LLM Judge의 의미 검증, 조회 결과 검증 및 제한적 재해석 |
| [Investigation Workbench](frontend/README.md) | 조회 이력·근거 표시, 후속 질의, 선택한 분석 결과의 보고서 초안 구성 |

## 데이터 및 평가

교육·분석용으로 생성된 맞춤형 모의 보험 DB의 구조를 분석하고 조회에 필요한 8개 CSV(약 243만 행)를 전처리하여 10개 테이블(약 428만 행)의 PostgreSQL 조회용 DB를 구축했습니다. 별도의 정답 검증용 합성 사례 DB로 비교 실험을 수행했습니다.

**B0:** LLM 직접 SQL 생성 · **B1:** Semantic Layer + QueryIR + 규칙 기반 SQL · **B2:** B1 + LLM Judge

| 평가 지표 | B0 | B1 | B2 |
| --- | ---: | ---: | ---: |
| 정답 제공률 (정상 응답 대상 45회) | 4.4% | **95.6%** | 93.3% |
| 확정 오답 건수 (전체 90회) | 6 | 2 | **0** |
| 불필요한 거절 건수 | 37 | 0 | 3 |
| 평균 응답 시간 | 2.16초 | 2.12초 | 3.98초 |

2026.12.09 · Claude Haiku 4.5 · 동일 합성 DB · 30문항 × 3회 × 3개 시스템(총 270회). 업무 의미를 정의한 조회 구조에서 정답 제공률이 개선되었고, Judge 추가 시 오답이 감소했으나 응답 시간 및 불필요한 재질문이 증가했습니다. 제한된 합성 사례 및 단일 모델 실험 결과이며 실제 업무 환경에서의 일반화 성능을 의미하지 않습니다.

[평가 재현 가이드](evaluation/README.md) · [프로젝트 Wiki](https://github.com/p-project-team4/insurance-agent/wiki)

> 본 프로젝트는 독립 PoC입니다. 보험사기 여부 판정이나 위험도 산출·보험금 지급 결정은 수행하지 않으며 실제 금융기관 내부망 및 기존 시스템과의 연계는 검증하지 않았습니다. 제공받은 원본 모의 데이터는 저장소에 공개하지 않으며 공개용 재현에는 합성 데이터를 활용합니다.

## 기술 스택

| 영역 | 기술 |
| --- | --- |
| AI / Backend | Python, LangGraph, FastAPI, Anthropic Claude |
| Semantic & Contract | YAML, Pydantic |
| Frontend | Streamlit |
| Database / Environment | PostgreSQL 16, Docker |
| Test & Evaluation | pytest, 자체 평가 하네스 |

## 로컬 실행

백엔드 및 API 키 없이 Mock 응답으로 UI를 확인할 수 있습니다.

```bash
git clone https://github.com/p-project-team4/insurance-agent.git
cd insurance-agent
git checkout develop
cd frontend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

실제 Agent 연결 및 합성 DB 기반 재현은 [백엔드](backend/README.md), [조회 엔진](agent/README.md), [Semantic Layer](semantic_layer/README.md), [평가 환경](evaluation/README.md) 문서를 참고하세요.

## Team

<table>
  <thead>
    <tr>
      <th align="center">박현서</th>
      <th align="center">홍승수</th>
      <th align="center">김준혁</th>
      <th align="center">이다영</th>
      <th align="center">서관우</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="center"><a href="https://github.com/gyeonseo"><img src="https://github.com/gyeonseo.png?size=160" width="96" alt="박현서 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/Seungsu228"><img src="https://github.com/Seungsu228.png?size=160" width="96" alt="홍승수 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/jkim1202"><img src="https://github.com/jkim1202.png?size=160" width="96" alt="김준혁 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/dayoung0311"><img src="https://github.com/dayoung0311.png?size=160" width="96" alt="이다영 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/640woo"><img src="https://github.com/640woo.png?size=160" width="96" alt="서관우 GitHub 프로필"/></a></td>
    </tr>
    <tr>
      <td align="center"><a href="https://github.com/gyeonseo">@gyeonseo</a></td>
      <td align="center"><a href="https://github.com/Seungsu228">@Seungsu228</a></td>
      <td align="center"><a href="https://github.com/jkim1202">@jkim1202</a></td>
      <td align="center"><a href="https://github.com/dayoung0311">@dayoung0311</a></td>
      <td align="center"><a href="https://github.com/640woo">@640woo</a></td>
    </tr>
    <tr>
      <td align="center">Team Lead<br/>Semantic Layer</td>
      <td align="center">AI Agent<br/>Backend</td>
      <td align="center">Data<br/>NL2SQL Engine</td>
      <td align="center">Validation<br/>Evaluation</td>
      <td align="center">UI<br/>조사 시나리오 · 평가셋</td>
    </tr>
  </tbody>
</table>

[협업 방식 및 데이터 관리 규칙](CONTRIBUTING.md)
