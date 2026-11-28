# FinResearch — Project Context and Engineering Guide

## 1. Instructions 

- Work incrementally, one explicitly requested milestone or task at a time. Do not generate the entire application in one pass.
- Before coding, inspect the repository, explain the intended changes and relevant engineering concepts briefly, and identify assumptions. Do not overwrite existing work without approval.
- Prefer simple, maintainable implementations over unnecessary abstractions. Explain important trade-offs and unfamiliar technologies.
- Use typed interfaces, validated inputs, clear module boundaries, meaningful errors and tests. Do not invent benchmark results or claim unimplemented capabilities.
- Run relevant tests and lint checks after changes where possible; report exact commands, results, limitations and remaining work. Never claim a test passed unless it ran successfully.
- Keep secrets out of source control. Update `.env.example`, dependencies, migrations and documentation when appropriate. Do not silently introduce paid services or additional infrastructure.
- Treat this document as the proposed design, not a description of completed work. Inspect code to determine actual status. Record material architecture changes in `docs/adr/` and keep this guide consistent with agreed decisions.

## 2. Product overview

**FinResearch — Agentic Financial Research & Intelligence Platform**

Financial analysts and researchers spend significant time reading annual filings, comparing financial performance, extracting exact figures and verifying claims. Basic document Q&A systems struggle with numerical reasoning, multi-document synthesis and evidence provenance.

Build a secure, multi-user research application that automatically imports public financial filings, supports private document uploads, retrieves qualitative and quantitative evidence, calculates financial metrics deterministically, and produces structured research reports with citations, tables and charts.

Target users: financial analysts, equity researchers, investors seeking factual research, and students. This is a research tool, not an investment recommendation or trading system.

### Initial scope

- Companies: Apple (AAPL) and Microsoft (MSFT).
- Fiscal years: 2022, 2023, 2024 (fixed historical MVP dataset).
- Primary documents: annual 10-K filings from SEC EDGAR; optional user-uploaded PDFs.
- Initial direct metrics: revenue, net income, operating income, total assets, total liabilities.
- Derived metrics: year-over-year revenue growth, net profit margin, operating margin and revenue CAGR.
- User-owned research workspaces with selected companies and years, document ingestion status, conversation history, research runs and saved reports.
- Start with text and basic table extraction; advanced chart interpretation and large-scale OCR are out of scope.


## 3. Architecture decisions

Use a **modular monolith** (one FastAPI codebase) plus separate Celery worker processes. Do not introduce microservices, Kubernetes, Kafka or arbitrary agent code execution in the initial implementation.

```mermaid
flowchart TD
    U[Browser] --> N[Nginx / HTTPS in deployment]
    N --> FE[Next.js frontend]
    N --> API[FastAPI REST and SSE]
    FE --> API
    API --> AUTH[Authentication and workspace authorization]
    AUTH --> S[Business services]
    S --> RE[LangGraph research engine]
    S --> Q[Redis broker]
    Q --> W[Celery workers: ingestion and long research]
    W --> SEC[SEC EDGAR APIs and filing archives]
    W --> RE
    W --> PG[(PostgreSQL)]
    W --> CH[(ChromaDB server)]
    W --> OBJ[(MinIO / S3)]
    RE --> PG
    RE --> CH
    RE --> LLM[LLM and embedding providers]
    W --> LLM
    S --> PG
    S --> OBJ
    S --> CACHE[(Redis cache / progress events)]
    RE --> CACHE
    W --> CACHE
    CACHE --> API
```

- PostgreSQL is authoritative for relational metadata, canonical chunks, financial facts, jobs and reports. Original document bytes live in object storage. Chroma indexes are rebuildable; Redis cache is disposable.
- ChromaDB is explicitly preferred over Qdrant or FAISS for this project. Use a centralized Chroma HTTP server accessed by both API and worker processes, not separate embedded PersistentClient instances. Start with one collection per workspace and enforce authorization in the backend.
- BM25 starts as a small workspace-scoped in-memory index built from canonical PostgreSQL chunks; rebuild/invalidate on corpus version changes. Filter the eligible corpus before ranking. Do not introduce another search service initially.
- Use SSE for server-to-client response/progress streaming. WebSockets are not required.
- Use typed, parameterized financial queries and deterministic Python calculation functions, never arbitrary LLM-generated SQL or Python execution.
- Local development uses Docker Compose; initial cloud demonstration uses one AWS EC2 instance with Nginx/HTTPS and S3. This is not a high-availability production deployment.

## 4. Technology stack

| Layer | Choice |
|---|---|
| Language / dependency management | Python 3.12, uv (commit lockfile) |
| API / configuration | FastAPI, Pydantic, pydantic-settings |
| Relational database | PostgreSQL, SQLAlchemy 2.x async, asyncpg, Alembic |
| Vector search | ChromaDB HTTP server |
| Sparse search / fusion | BM25 (e.g. rank-bm25), reciprocal rank fusion |
| Reranking | FlashRank or hosted reranker; decide after baseline |
| AI orchestration | LangGraph, LangChain where useful |
| LLM / embedding | Hosted APIs; provider-independent interfaces; exact models TBD |
| Parsing | Evaluate HTML parser and Docling/PyMuPDF for PDF; exact choice TBD |
| Cache / broker | Redis, Celery |
| Object storage | MinIO locally, AWS S3 deployed |
| Authentication | Argon2id, short-lived JWT access token, rotating opaque refresh token |
| Frontend | Next.js, TypeScript, Tailwind CSS |
| Streaming | Server-Sent Events |
| Testing / quality | Pytest, pytest-asyncio, Ruff, integration tests |
| Observability | Structured logs, Langfuse; optional metrics later |
| Deployment | Docker Compose, GitHub Actions, AWS EC2, S3, Nginx |

Developer machine: MacBook Air M2, 8 GB RAM. Start only required containers for each milestone; prefer hosted models, modest worker concurrency and small datasets. Pin compatible dependencies when implementing; do not assume unverified latest versions.

## 5. End-to-end data flow

### A. Workspace creation and ingestion

1. User registers/logs in and creates a workspace, selecting AAPL, MSFT and FY2022–2024.
2. API validates ownership and selections, persists workspace and selected company/year records, and initiates ingestion via an explicit ingest endpoint (frontend may call it immediately after creation).
3. API persists job records and enqueues Celery tasks using Redis, then returns HTTP 202 and job identifiers. UI polls job status initially.
4. Worker resolves ticker to CIK, fetches filing metadata, selects annual filings and downloads original filing HTML from SEC archives. Store original files in MinIO/S3 with source URL, accession number, filing date and hash.
5. In parallel where appropriate, fetch structured XBRL company facts. Normalize supported metrics and persist financial facts in PostgreSQL with provenance.
6. Parse filing HTML or uploaded PDFs, retaining section headings, table context and source locations. Chunk by section, preserve canonical chunks in PostgreSQL, embed in batches, and upsert deterministic IDs into ChromaDB. Build/invalidate BM25 index.
7. Mark each document indexed only when its required storage/index operations are complete. Update workspace readiness and corpus index version. Failed/partial documents must be visible, not silently ignored.

### SEC data sources

- Official documentation: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
- Company submissions: `https://data.sec.gov/submissions/CIK{10_digit_cik}.json`
- Company facts: `https://data.sec.gov/api/xbrl/companyfacts/CIK{10_digit_cik}.json`
- Filing documents: `https://www.sec.gov/Archives/edgar/data/{cik_without_leading_zeros}/{accession_without_dashes}/{primary_document}`
- Ticker mapping: `https://www.sec.gov/files/company_tickers.json`
- Apple CIK: 0000320193; Microsoft CIK: 0000789019.
- Use a descriptive User-Agent with contact information, conservative rate limiting, timeouts, retry/backoff and caching; consult current SEC fair-access guidance before live integration. SEC APIs supply metadata/facts; original filing content comes from archives.
- Annual filings can include comparative prior-year figures. Do not identify the reporting period using only the filing's `fy` field. Validate actual period start/end, form, units, accession and filing dates. Distinguish duration metrics (revenue/profit) from instant metrics (assets/liabilities). Preserve amendments/restatements and define a consistent selection policy (latest suitable annual fact for the requested period by default, with provenance). Different companies may use different XBRL concepts; implement explicit canonical metric mappings. Missing or incompatible facts must not be fabricated.


## 6. Core module responsibilities

| Module | Responsibility |
|---|---|
| Auth | Registration, login, token refresh, logout, current user |
| Workspace | CRUD, ownership, company/year scope, readiness |
| Documents / storage | Upload validation, file storage, metadata, access-controlled source URLs |
| SEC client | Filing discovery/download, company facts, caching and external rate limiting |
| Ingestion | Parsing, chunking, embedding, indexing, job status and retries |
| Financial engine | Metric normalization, provenance, parameterized lookup |
| Retrieval engine | Dense search, BM25, fusion, reranking, context construction |
| Research engine | Query classification, planning, routing, tool execution, verification |
| Calculation engine | Typed deterministic financial functions |
| Report engine | Structured output, evidence references, report persistence |
| Evaluation | Retrieval benchmarks, numerical correctness, citation checks, latency/cost |


## 7. Repository layout (grow incrementally)

```text
FinResearch/
├── AGENTS.md
├── README.md
├── .env.example
├── .gitignore
├── docker-compose.yml
├── .github/workflows/
├── docs/
│   ├── architecture.md
│   └── adr/
├── backend/
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── Dockerfile
│   ├── alembic.ini
│   ├── alembic/
│   ├── app/
│   │   ├── main.py
│   │   ├── core/              # config, security, exceptions
│   │   ├── db/                # base, session
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── api/               # dependencies, v1 routers
│   │   ├── services/          # auth, workspace, storage, SEC, financial, reports
│   │   ├── ai/                # ingestion, retrieval, agents, tools, evaluation
│   │   └── workers/           # celery app, tasks
│   └── tests/
└── frontend/
```

Use API → service → database/AI adapters separation; avoid needless abstraction layers. Keep route handlers thin. Do not scaffold empty modules for future features unless needed. Use Alembic migrations rather than `create_all()` for deployed schema changes.

## 8. Evaluation, deployment and definition of done

- Unit tests: calculation edge cases, normalization, chunking, security helpers.
- Integration tests: PostgreSQL migrations/constraints, auth refresh/revocation, cross-workspace isolation, Chroma indexing, Redis/Celery flows, storage. Mock external APIs in routine CI; optional live tests explicitly opt in.
- Ingestion reliability: duplicate tasks, partial indexing, API rate limits, stale jobs, worker failures.
- Retrieval experiments: dense baseline → hybrid/RRF → reranking → optional decomposition; compare Recall@K and MRR on a labeled dataset with stable settings.
- Financial evaluation: exact/normalized numerical correctness, period/unit handling, citation correctness, unsupported-claim rate. Use curated questions and optionally FinQA (https://finqasite.github.io/) or TAT-QA (https://github.com/NExTplusplus/TAT-QA) where relevant; these benchmarks may need adaptation to this corpus.
- Performance: P50/P95 latency, cache hit rate, cost per query, concurrency and job success rate. Log actual measured values and methodology, never fabricate improvements.
- Observability: structured logs with request_id, workspace_id, run_id and job_id; Langfuse traces for model/tool calls, latency and cost. Avoid leaking private text/secrets in traces.
- Local Compose: PostgreSQL first, then Redis, Chroma server and MinIO as needed. Use named volumes, health checks and internal networking. API/frontend may run directly on host during development. Typical host ports: API 8000, frontend 3000, Postgres 5432, Redis 6379, Chroma 8001 mapped to container port as configured, MinIO 9000. Bind dev-only services to localhost where possible.
- Deployment: Dockerized API/frontend/worker, EC2 + Nginx HTTPS, S3 for originals, private database/cache/vector endpoints, persistent volumes/backups and basic CI checks. Managed RDS/ElastiCache, replicas and stronger isolation are later scaling options.
- Final portfolio evidence: reproducible setup, architecture diagram, ADRs, tested deployed demo, benchmark report, clear README and short demo video. No resume claims beyond actual implementation and measurements.

