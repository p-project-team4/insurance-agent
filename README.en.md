# Insurance Fraud Investigation Support AI Agent

**Semantic Layer–based natural-language data retrieval and validation of analytical evidence**

Gachon University AI P-Practical Project · Industry-proposed project by Korea Credit Information Services · 5 team members · Sep–Dec 2026

An AI agent that helps insurance information analysts retrieve additional data without writing SQL, review the evidence behind query results, and prepare response materials for insurers.

[한국어](README.md) · [Features](#features) · [Architecture](#system-architecture) · [Data and Evaluation](#data-and-evaluation) · [Run Locally](#run-locally) · [Team](#team)

![Insurance fraud investigation workbench](docs/assets/workbench.jpg)

*Mock response in the implemented Streamlit workbench. The figures and dates shown are illustrative.*

## Problem and Approach

Through industry mentoring, we refined the use case around additional data analysis and insurer response workflows performed by analysts at Korea Credit Information Services.

Insurance data involves complex relationships between incidents, policies, claims, and payments. For example, when answering **“What is the total amount paid for incidents that occurred in 2019?”**, confusing the incident month with the payment month can produce syntactically valid SQL that returns the wrong results.

**Core design:** Separate LLM-based query interpretation from SQL generation, explicitly define business semantics, and validate them throughout the retrieval workflow.

## Features

- **Natural-language data retrieval** — Query a subject's incident, claim, and payment history and examine results in tables and charts.
- **Ambiguity handling and follow-up queries** — Request clarification when conditions are unclear and carry prior query conditions into subsequent analysis.
- **Evidence review** — Examine query scope, metric and date definitions, processing details, and validation information.
- **Response preparation** — Generate a Markdown report draft from results and evidence selected by the analyst.

![Analysis results and draft response report](docs/assets/report-draft.jpg)

*Draft response report generated using mock responses. The interface is shown in Korean.*

## System Architecture

```mermaid
flowchart LR
    U["Natural-language query"] --> G["Guard · Scope<br/>Clarify"]
    subgraph A["LangGraph · Agent Orchestration"]
        direction LR
        G --> S["Semantic Layer<br/>→ QueryIR"]
        S -->|"B1 · default"| E["SQL Compiler<br/>→ Execution"]
        S -.->|"B2 · optional"| J["LLM Judge<br/>Semantic validation"]
        J -->|PASS| E
        E --> V["Result Validator"]
    end
    V --> O["Query results<br/>Evidence · Report draft"]
    C["Logical Catalog<br/>Metrics · Dimensions · Rules"] -.-> S
    E <-->|Read-only| DB[("PostgreSQL")]

    classDef io fill:#E8EEF7,stroke:#6986AC,color:#17365D,stroke-width:1px;
    classDef semantic fill:#DFEBDD,stroke:#68896B,color:#254D32,stroke-width:1.5px;
    classDef validate fill:#F5EAD6,stroke:#B58B48,color:#624716,stroke-width:1px;
    classDef engine fill:#E2E8F0,stroke:#64748B,color:#293A50,stroke-width:1px;
    class U,O io;
    class C,S semantic;
    class G,J,V validate;
    class E,DB engine;
```

*Conceptual diagram focusing on the successful query path. The default API setting, `QUERY_SERVICE_JUDGE=off`, passes the interpreted QueryIR directly to the query engine (B1-style routing). Only B2, configured with `QUERY_SERVICE_JUDGE=claude`, adds LLM-based semantic validation before SQL generation. See the [backend setup guide](backend/README.md) for connecting the actual LLM interpreter and query engine, and for mock-data-only restrictions.*

Ambiguous or disallowed queries branch to statuses such as CLARIFY or BLOCK. If semantic validation (B2) or result validation fails, the system can reinterpret the query within a bounded retry limit; it returns ABSTAIN when that limit is exceeded.

### Core Components

| Component | Implementation |
| --- | --- |
| [Semantic Layer](semantic_layer/README.md) | Defines business metrics, aggregation grain, date semantics, and rules in a YAML-based Typed Logical Catalog and structures natural-language queries. |
| [QueryIR & SQL Compiler](agent/README.md) | Represents business semantics in a shared query plan, generates SQL using rules, and executes read-only queries. |
| [Agent & Validation](backend/README.md) | Uses LangGraph for conditional routing, optional LLM judging, result validation, and bounded reinterpretation. |
| [Investigation Workbench](frontend/README.md) | Displays query history and evidence, supports follow-up queries, and drafts reports from selected analysis results. |

## Data and Evaluation

We preprocessed eight CSV files (approximately 2.43 million rows) from a custom mock insurance database created for educational and analytical use, building a PostgreSQL query database with ten tables (approximately 4.28 million rows). The comparative experiment used a separate synthetic case database with known ground-truth answers.

<table>
  <tr>
    <td align="center"><strong>95.6%</strong><br/>B1 correct-answer rate<br/><sub>45 answer-expected trials</sub></td>
    <td align="center"><strong>0</strong><br/>B2 definitive wrong answers<br/><sub>90 total trials</sub></td>
    <td align="center"><strong>270</strong><br/>Total evaluation runs<br/><sub>30 questions × 3 runs × 3 systems</sub></td>
  </tr>
</table>

| System | Configuration |
| --- | --- |
| **B0** | Direct SQL generation by an LLM |
| **B1** | Semantic Layer + QueryIR + rule-based SQL |
| **B2** | B1 + LLM Judge |

| Evaluation metric | B0 | B1 | B2 |
| --- | ---: | ---: | ---: |
| Correct-answer rate (45 answer-expected trials) | 4.4% | **95.6%** | 93.3% |
| Definitive wrong answers (90 total trials) | 6 | 2 | **0** |
| Unnecessary refusals | 37 | 0 | 3 |
| Mean response time | 2.16 s | 2.12 s | 3.98 s |

**Experimental setup:** Dec 9, 2026 · Claude Haiku 4.5 · Same synthetic database · 30 questions × 3 runs per system (90 trials per system).

Explicitly modeling business semantics in B1 improved the correct-answer rate. Adding the Judge in B2 reduced definitive wrong answers but increased response latency and unnecessary refusals. These results are limited to synthetic cases and a single model and do not demonstrate generalization to real-world workflows.

[Evaluation reproduction guide](evaluation/README.md) · [Project Wiki](https://github.com/p-project-team4/insurance-agent/wiki)

> This project is an independent proof of concept. It does not determine whether fraud occurred, calculate risk scores, or make insurance payment decisions. Integration with real financial institution networks and existing systems has not been validated. The supplied original mock dataset is not published in the repository; public reproduction uses synthetic data.

## Tech Stack

| Area | Technologies |
| --- | --- |
| AI / Backend | Python, LangGraph, FastAPI, Anthropic Claude |
| Semantic & Contract | YAML, Pydantic |
| Frontend | Streamlit |
| Database / Environment | PostgreSQL 16, Docker |
| Test & Evaluation | pytest, custom evaluation harness |

## Run Locally

Preview the UI with mock responses without a backend or API key. The command below ensures mock mode even if `API_URL` is already set in the shell (macOS/Linux).

```bash
git clone https://github.com/p-project-team4/insurance-agent.git
cd insurance-agent
git checkout develop
cd frontend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
API_URL="" streamlit run app.py
```

For actual agent connectivity and synthetic database reproduction, see the [backend](backend/README.md), [query engine](agent/README.md), [Semantic Layer](semantic_layer/README.md), and [evaluation environment](evaluation/README.md) documentation.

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
      <td align="center"><a href="https://github.com/gyeonseo"><img src="https://github.com/gyeonseo.png?size=160" width="80" alt="박현서 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/Seungsu228"><img src="https://github.com/Seungsu228.png?size=160" width="80" alt="홍승수 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/jkim1202"><img src="https://github.com/jkim1202.png?size=160" width="80" alt="김준혁 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/dayoung0311"><img src="https://github.com/dayoung0311.png?size=160" width="80" alt="이다영 GitHub 프로필"/></a></td>
      <td align="center"><a href="https://github.com/640woo"><img src="https://github.com/640woo.png?size=160" width="80" alt="서관우 GitHub 프로필"/></a></td>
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
      <td align="center">UI<br/>Investigation scenarios · Evaluation dataset</td>
    </tr>
  </tbody>
</table>

[Collaboration and data management guidelines](CONTRIBUTING.md)
