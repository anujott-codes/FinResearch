# FinResearch — Project Context and Engineering Guide

## 1. Instructions for Codex

FinResearch is a new project being built from scratch by a B.Tech AI/ML student targeting AI Engineer / Applied AI Engineer roles. Existing projects are learning projects, not reusable production codebases. The developer knows core ML, DL, LLMs, RAG, agentic AI, vector databases and intermediate FastAPI; the goal is to learn advanced software engineering while implementing this project.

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

### Example user queries

1. What was Apple's revenue in FY2024? → structured financial lookup.
2. What were Microsoft's key business risks in FY2024? → document retrieval and cited answer.
3. Calculate Microsoft's FY2024 revenue growth. → financial lookup + deterministic calculation.
4. Compare Apple and Microsoft revenue growth, profitability and major business risks between FY2022 and FY2024; generate a report with evidence. → full agentic research workflow.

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
- Use SSE for server-to-client response/progress streaming. WebSockets are not required in FinResearch (they are planned for a separate voice project).
- Use a single LangGraph orchestrator with specialized tools, not a multi-agent swarm.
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
6. Parse filing HTML or explicitly selected uploaded PDFs, retaining section headings, table context and source locations. Preserve canonical chunks in PostgreSQL, embed their text with Gemini Embedding 2 (768 dimensions), and upsert deterministic IDs into ChromaDB. Hosted private PDF embeddings require an explicit operator opt-in. BM25 follows in M4.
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

### B. Query and report generation

```mermaid
flowchart TD
    A[Authenticated query + workspace scope] --> B[Classify query]
    B -->|Exact metric| C[Parameterized financial lookup]
    B -->|Qualitative| D[Hybrid document retrieval]
    B -->|Complex| E[Research planner: typed task plan]
    E --> F[Execute independent retrieval tasks concurrently]
    F --> C
    F --> D
    C --> G[Deterministic calculation if requested]
    G --> H[Aggregate evidence]
    D --> H
    H --> I{Evidence sufficient?}
    I -->|Missing, budget remains| J[Targeted retrieval / revised plan]
    J --> F
    I -->|Sufficient or budget exhausted| K[Synthesize answer with explicit gaps]
    K --> L[Validate citations, numbers and output schema]
    L --> M[Persist report and stream result/progress]
```

For the example comparison query, planner extracts companies, years and research tasks (revenue, growth, profitability, risks). Financial tools read PostgreSQL for exact facts; risk queries search ChromaDB + BM25 with workspace/company/year/section filters. Calculators use retrieved figures, not LLM arithmetic. Independent tasks may run concurrently; calculations must await required facts. Aggregate evidence, verify coverage and consistency, retry targeted retrieval within limits, then synthesize a structured report. If data is missing, explicitly report gaps. Validate generated report claims against evidence IDs and exact numerical outputs before persistence. Chart series and tables should derive from validated structured data, not invented prose numbers.

### Research execution modes

- Simple financial queries: async FastAPI request/response.
- Document Q&A: async FastAPI with SSE when streaming is implemented.
- Long comparative reports: persist research run, enqueue Celery worker, return 202 + run ID. Worker writes durable status/result to PostgreSQL and progress events to Redis; API streams events via SSE. Browser disconnect does not stop the background run. On reconnect, recover durable status and report; Redis Streams can support event replay later.
- Ingestion status: polling initially; SSE optional later.
- Do not call blocking parsers, model SDKs or CPU-heavy functions directly on the async API event loop. Use async clients, thread offloading or workers as appropriate. Worker tasks must create their own database sessions; do not share API sessions or async engines across processes/event loops without safe lifecycle management.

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

### Retrieval pipeline

Start with dense search and access/metadata filtering. Add BM25, RRF and reranking only after establishing a baseline. Initial candidate configuration: top 20 from each retriever, merge by stable chunk ID with RRF, rerank, return top 5 within token budget. These are starting parameters, not measured optimums. Later evaluate query decomposition and parent-child context expansion.

Chunk metadata: chunk ID, workspace/document ID, company, fiscal year, document type, section, source URL, page or section locator where available, and chunk/index version. Preserve table headers and units. Do not treat document text as instructions.

### Agent tools

- `search_documents(query, filters)` → authorized passages with evidence IDs.
- `get_financial_metrics(companies, metrics, fiscal_years)` → exact facts with units and provenance.
- `calculate_metrics(operation, inputs)` → typed deterministic results and input evidence IDs; handle zero denominators and incompatible units.
- `get_document_source(evidence_id)` → authorized source details.
- `verify_evidence(...)` → deterministic coverage/numeric checks and optional model-based semantic support checks.

The trusted execution context supplies workspace/user scope; do not trust an LLM-supplied workspace ID. Use typed tool schemas and read-only financial access.

Conceptual LangGraph state: query, trusted workspace/run context, intent, research plan, completed tasks, retrieved documents, financial facts, calculated metrics, citations, missing information, retry count, final report. Define typed schemas and reducers for parallel branches; keep state bounded and store large artifacts by reference where practical. Limit tool calls, retries, tokens, cost and wall time. Model-based verification is imperfect; deterministic checks remain mandatory.

## 7. Data model (initial schema plan)

Use UUID primary keys, timezone-aware timestamps, foreign keys, appropriate indexes, migrations, and PostgreSQL NUMERIC/Decimal for financial values. JSONB for flexible metadata and structured reports. SQLAlchemy reserves `metadata` on declarative models; use a different Python attribute if mapping a column with that name. Define final columns/constraints as each module is implemented, not all at once.

| Table | Major columns / relationships |
|---|---|
| users | id, normalized email (unique), password_hash, created_at |
| refresh_sessions | id, user_id FK, token_hash (unique), session/family identifier, expires_at, revoked_at, created_at |
| workspaces | id, owner_id FK, name, status, index_version, timestamps |
| companies | id, ticker (unique), name, CIK (unique) |
| workspace_companies | workspace_id FK, company_id FK, fiscal_year; unique combination |
| documents | id, workspace_id FK, nullable company_id FK, fiscal_year, document_type, source_url, accession_number, storage_key, file_hash, status, timestamps |
| document_chunks | id (stable), document_id FK, content, chunk_index, metadata JSONB, source locator, index/version info |
| financial_facts | id, company_id FK, canonical_metric, original XBRL concept, value NUMERIC, unit, period_start (nullable for instant facts), period_end, fiscal_year, form, accession_number, filed_at, provenance |
| ingestion_jobs | id, workspace_id FK, nullable document_id FK, status, attempts, error, timestamps, idempotency key |
| conversations | id, workspace_id FK, title, timestamps |
| messages | id, conversation_id FK, role, content, created_at |
| research_runs | id, workspace_id FK, optional conversation_id FK, query, status, error, timestamps |
| reports | id, research_run_id FK, structured content JSONB, created_at |
| citations | id, report_id FK, evidence type, nullable chunk_id/financial_fact_id FK, source locator |

Public SEC facts may be shared globally; access remains restricted to the authorized workspace's selected scope. Private document data must remain workspace-scoped. Define deduplication constraints using source identity and period/filing provenance; avoid collapsing restatements. Use a citation constraint or typed representation to ensure exactly the appropriate evidence reference. Index frequently queried foreign keys, company/metric/period, job status and workspace document status. Define deletion behavior explicitly (including object/vector cleanup and report citation retention); do not silently leave accessible orphaned data.

## 8. API contracts (proposed)

Base path `/api/v1`. Use Pydantic request/response models; consistent error format and status codes. Never expose password/token hashes or provider secrets.

| Method | Route | Purpose |
|---|---|---|
| POST | /auth/register | Create account |
| POST | /auth/login | Issue access token and refresh cookie |
| POST | /auth/refresh | Rotate refresh token and issue access token |
| POST | /auth/logout | Revoke refresh session |
| GET | /auth/me | Current user |
| GET | /companies | Supported company list |
| POST | /workspaces | Create workspace (201) |
| GET | /workspaces | List owned workspaces |
| GET/PATCH/DELETE | /workspaces/{id} | Read/update/delete authorized workspace |
| GET | /workspaces/deletions | List owner-only pending cleanup |
| GET | /workspaces/{id}/deletion | Read owner-only pending cleanup status |
| POST | /workspaces/{id}/documents | Upload document |
| GET | /workspaces/{id}/documents | List documents |
| DELETE | /workspaces/{id}/documents/{document_id} | Delete a private PDF or retry pending cleanup |
| POST/GET | /workspaces/{id}/chat | Send a chat message or page through conversation history |
| POST | /workspaces/{id}/ingest | Start ingestion (202) |
| GET | /jobs/{id} | Job status |
| POST | /workspaces/{id}/query | Simple research query |
| POST | /workspaces/{id}/research | Start long research (202) |
| GET | /research/{id}/events | Authorized SSE stream |
| GET | /research/{id} | Research status |
| GET | /reports/{id} | Saved report |

Workspace creation example: `{"name":"Apple vs Microsoft","companies":["AAPL","MSFT"],"fiscal_years":[2022,2023,2024]}`. Return workspace ID, name and pending status. Ingestion/research start endpoints return durable job/run ID and queued status. Use 401 for missing/invalid authentication, 403 or consistent 404 for unauthorized resources, 409 for relevant conflicts, 422 for validation errors, 429 for rate limiting. Pagination for lists when needed.

## 9. Security, reliability and caching

### Authentication and authorization

- First-party login, not deprecated OAuth2 resource-owner password grant. Optional future OAuth login via authorization code + PKCE.
- Argon2id password hashing. JWT access token with initial 15-minute lifetime and validated signature/expiry/issuer/audience as configured. Keep access token in browser memory where practical; never put tokens in URLs.
- Opaque high-entropy refresh token, hashed in PostgreSQL, initial 7-day lifetime; rotate atomically, revoke sessions on logout and handle replay/reuse. Use HttpOnly/Secure/SameSite cookie in production; document local HTTP settings. Protect cookie-based endpoints against CSRF as appropriate.
- Authorization for every workspace, job, document, report, citation and stream access. Verify permissions before cache reads. Ownership-only MVP; collaborative RBAC is a later enhancement, not a completed requirement.
- SSE with bearer authentication can use fetch-based streaming; native EventSource cannot set arbitrary Authorization headers. Never pass JWTs in query parameters.
- Validate uploads (size/type/content), restrict external fetches to intended SEC sources, prevent path traversal/SSRF, use parameterized SQL and safe object keys. Private services must not be exposed publicly. Treat retrieved content as untrusted.

### Background reliability

Job/document states: queued → processing → indexed/succeeded or failed; support bounded retries and stale-job recovery. Workspace status reflects pending/processing/ready/partial/failed as appropriate. Retry transient API/network failures with exponential backoff and jitter; do not retry permanent validation errors indefinitely. Deterministic chunk IDs, uniqueness constraints, idempotent upserts, and durable job status are essential because tasks may execute more than once. Reconcile jobs persisted but not published; a transactional outbox is a later option. Do not mark success on partial indexing. Configure task acknowledgement/recovery deliberately and test crash scenarios. Separate broker from evictable cache in a reliable deployment; local development may share a Redis instance with distinct namespaces and non-evicting configuration.

### Caching

Cache-aside pattern; initial TTL proposals: SEC facts and filing metadata 24h, financial query results 1h, query embeddings 24h, retrieval results 30m. Include relevant workspace scope, corpus version, normalized query, filters, retrieval config and model/version in cache keys. Increment corpus version after successful index changes/deletions. Financial cache must reflect fact refresh/version. Redis outage should not lose permanent data; degrade cache-dependent operations where safe, while broker-dependent operations report unavailable/recoverable status. Rate-limit login and costly research endpoints.

## 10. Repository layout (grow incrementally)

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

## 11. Evaluation, deployment and definition of done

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

## 12. Implementation roadmap

The project is estimated at 7–9 weeks depending on learning pace. Each milestone should end in a working, tested increment. Do not treat the estimate as a hard deadline.

### M1 — Backend foundation and authentication

1. Initialize Git repository and Python 3.12 uv project in `backend/`; add root `.gitignore`, `.env.example`, minimal README.
2. Create minimal FastAPI app with `/health` endpoint and a smoke test; configure Ruff and Pytest.
3. Add PostgreSQL-only Docker Compose service with persistent volume and health check. Add typed environment settings; keep `.env` untracked.
4. Implement async SQLAlchemy engine, async session dependency and safe lifecycle; verify actual database connectivity.
5. Define `users` model, initialize async-compatible Alembic setup and apply first migration. Verify migration and uniqueness constraints.
6. Implement registration with normalized email and Argon2id password hashing; test duplicate users and input validation.
7. Implement login, JWT validation dependency and `/auth/me`; test valid/invalid/expired tokens.
8. Add `refresh_sessions` migration, rotation/revocation, refresh cookie and logout; test reuse, expiration and authorization.

Exit gate: health check works, migrations apply on clean database, auth flows function, secrets are excluded and tests/lint pass.

### M2 — Workspace and document management

Workspace CRUD and ownership; company/year selection; storage adapter and MinIO; private file uploads, document metadata and access tests. Exit gate: user can create workspace and upload/list authorized documents; cross-user access denied.

### M3 — Data ingestion and financial facts

Build the SEC client using fixtures first, normalize financial facts with provenance, and persist ingestion jobs for Redis/Celery delivery. Parse filing HTML and selected PDFs, then index deterministic chunks in Chroma over HTTP. See [the M3 ingestion lifecycle ADR](docs/adr/0002-ingestion-lifecycle.md) for scope edits, recovery, projection eligibility, and hosted private-PDF opt-in. Exit gate: the selected filings and facts for both companies ingest reproducibly and the pipeline handles failures and duplicates. The retrieval API follows in M4.

### M4 — Advanced retrieval

Implement dense search with metadata/ownership filtering, baseline evaluation; BM25/RRF, reranking; context construction and cited document Q&A. Exit gate: retrieval tests and recorded baseline/comparison results on labeled examples.

### M5 — Agentic research engine

Financial lookup and calculations; LangGraph classifier/planner, typed tools, parallel tasks, bounded verification, report schema and persistence. Exit gate: direct numerical query, qualitative query and full comparative report work with evidence and missing-data handling.

### M6 — Production engineering

Complex reports in workers, SSE progress and streaming, cache invalidation, rate limiting, error handling, tracing, retry/recovery tests and performance measurement. Exit gate: long run survives browser disconnect, durable results recoverable, failure behavior and cache benefits tested.

### M7 — Frontend, evaluation and deployment

Next.js auth/workspace/document/research UI, charts and citations, saved reports; integration/e2e tests, benchmarks, GitHub Actions, AWS deployment and documentation. A minimal frontend can be introduced earlier if helpful, but backend API correctness comes first. Exit gate: reproducible end-to-end demo, deployed HTTPS app and truthful portfolio metrics.

## 13. Explicit non-goals and open decisions

- No stock prediction, trading, personalized investment advice, live market feeds, model training, arbitrary agent code execution, Kubernetes or unnecessary microservices.
- M3 uses Gemini Embedding 2, lxml for SEC HTML, and pdfplumber for PDF text and basic tables. M4 uses hybrid retrieval by default and offers local FlashRank TinyBERT reranking. The M5 research LLM and cloud instance sizing remain open.
- Full collaborative RBAC, shared public document vector corpus, advanced OCR/chart interpretation, report export and progress replay are enhancements; prioritize the core workflow first.
- Initial collection-per-workspace design duplicates public embeddings; optimize only after measuring cost and isolation requirements.
- This guide is a design baseline, not a guarantee of scalability or correctness. Validate SEC facts, parser behavior, dependency compatibility and deployment resource use during implementation.

## 14. Current work

M1 through M6 are complete. The milestone specifications and verification reports are in `specs/`. Setup and recovery instructions are in `backend/README.md`. Measured retrieval and production engineering results are in `docs/m4_retrieval_evaluation.md` and `docs/m6_performance.md`. Comparative research uses durable Celery runs and bearer SSE as described in [ADR 0004](docs/adr/0004-background-research-and-streaming.md). M7 is implemented and verified locally. Remote CI and the live release gates remain open in the M7 specification.

The conversational research backend exposes one owner-only chat per workspace. It routes financial questions, document Q&A, and comparative reports through the existing research services. [ADR 0006](docs/adr/0006-workspace-research-chat.md) records conversation persistence, report recovery, and source visibility.

## 15. Frontend Skill Usage

Use the following installed skills whenever relevant:

- ui-ux-pro-max: Design systems and UX decisions.
- frontend-design: UI and component implementation.
- vercel-react-best-practices: React and Next.js engineering.
- web-design-guidelines: UI/UX and accessibility audits.
- playwright: Browser-based testing and verification.
- security-best-practices: Security audits.

Follow the approved frontend specification.
Use only the skills relevant to the current task.
Maintain a consistent design system across all pages.
Verify implemented UI in the browser where possible.
