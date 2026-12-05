# M5 Agentic Research Engine

## Metadata

- Task: m5_agentic_research_engine
- Status: COMPLETED
- Created: 2026-12-04
- Dependencies: Completed M1–M4, PostgreSQL at revision `0004_data_ingestion_facts`, M3 SEC facts, M4 published SEC chunks and Chroma for document tasks, and an explicitly configured research model for assisted planning and narrative evidence selection

## 1. Objective

Answer exact financial questions from normalized SEC facts, calculate the supported ratios and growth rates with Python, answer qualitative questions with filing excerpts, and save a comparative research report with traceable evidence. Cover Apple and Microsoft for FY2022–2024, including workspaces with incomplete ingestion. The report must identify missing evidence at the level of each requested company, period and output.

The milestone must demonstrate Apple FY2024 revenue, Microsoft FY2024 revenue growth, Microsoft FY2024 business risks, and an Apple–Microsoft FY2022–2024 comparison of revenue growth, profitability and major business risks.

## 2. Current State

- [AGENTS.md](../AGENTS.md) §5 outlines classification, concurrent evidence retrieval, bounded follow-up, validation and report persistence. §12 puts background execution and SSE in M6. The M5 research model is open.
- [financial_facts.py](../backend/app/services/financial_facts.py) exposes `CONCEPTS`, `INSTANT`, `normalize()`, `preferred_facts()` and `persist_facts()`. M3 normalizes company-specific annual periods and USD observations, retains amended and comparative observations, and prefers the newest suitable filing after excluding conflicting observation groups. The fact table uses `NUMERIC`, provenance JSONB and `ix_financial_facts_lookup`. There is no owner-scoped financial read API or calculator.
- [models.py](../backend/app/db/models.py) holds `Workspace`, `WorkspaceCompany`, `FinancialFact` and `DocumentChunk`. `WorkspaceCompany` stores the selected company/year pairs. [patch_workspace()](../backend/app/services/workspaces.py) advances the document index version only if the eligible document set changes. A facts-only scope edit can leave that version unchanged. `delete_workspace()` marks a workspace as deleting before external cleanup.
- [api/retrieval.py](../backend/app/api/retrieval.py) serves the M4 `POST /workspaces/{workspace_id}/query` with `SearchRequest` and `AnswerResponse`, alongside search and evidence lookup. [services/retrieval.py](../backend/app/services/retrieval.py) provides `rank_passages()`, `read_projection()`, `check_projection()` and `get_document_source()`. Eligibility uses published canonical chunks in the current scope. [document_qa.py](../backend/app/services/document_qa.py) caps context and validates quote membership. Exact quote membership alone leaves semantic entailment open.
- [main.py](../backend/app/main.py) initializes optional retrieval resources during lifespan and uses sanitized errors. [session.py](../backend/app/db/session.py) supplies an async session factory. [answers.py](../backend/app/ai/answers.py) has an async HTTP Gemini adapter for M4. [pyproject.toml](../backend/pyproject.toml) has no LangGraph dependency. The current Alembic head is [0004_data_ingestion_facts](../backend/alembic/versions/0004_data_ingestion_financial_facts.py). There are no research run, report or citation tables.
- [M3 fixtures](../backend/tests/fixtures/m3/manifest.json) specify 30 expected fact values and preferred filing identities. [M4 labels](../backend/tests/fixtures/m4/questions.json) and [evaluation notes](../docs/m4_retrieval_evaluation.md) provide passage hashes, fiscal years, source locators, negative cases and real retrieval limitations. [test_retrieval_api.py](../backend/tests/test_retrieval_api.py) covers canonical eligibility, opt-ins and projection races.

## 3. Scope

### In Scope

- Read the five M3 direct metrics and calculate year-over-year revenue growth, net profit margin, operating margin and revenue CAGR.
- Build one typed LangGraph workflow with intent classification, plan validation, scoped tools, concurrent qualitative/financial retrieval, evidence verification, one targeted follow-up round, and structured output.
- Add owner-authorized synchronous research queries and saved comparative reports with historical fact values, citation references, explicit gaps, and chart-ready data.
- Apply and verify one Alembic migration. Document API usage, hosted model setup, security decisions and verification evidence.

### Out of Scope

- M6 research queues, 202 responses, research recovery after disconnect, SSE, Redis research state, result caching, rate limits and tracing integrations.
- M7 UI, chart rendering, report exports, deployment, and conversation or message persistence.
- New fiscal periods, companies, metrics, private PDFs in the M5 workflow, arbitrary model tool execution, retrieval tuning and new ingestion sources. The existing M4 private PDF behavior remains available under its current controls.

## 4. Requirements

### Functional Requirements

- **FR-01.** Read direct metrics for authorized company/year pairs with parameterized SQL, M3 preferred-observation selection, exact Decimal values and verifiable filing provenance. Distinguish absent or conflicting facts from confirmed zero.
- **FR-02.** Compute the four supported derived metrics with typed, deterministic functions. Every result identifies its inputs and periods. Missing, out-of-scope or incompatible inputs and invalid denominators produce typed gaps.
- **FR-03.** Classify plain-language queries into financial, qualitative, comparative or clarification outcomes. The four milestone examples must route correctly. Recognize the documented exact financial question templates locally. Bound and validate any hosted plan before dispatching tools.
- **FR-04.** Use canonical M4 retrieval for qualitative evidence. Restrict document tasks to selected SEC filings and return exact source excerpts with document evidence IDs. Comparative risk tasks require Item 1A evidence for each requested company/year.
- **FR-05.** Execute independent tasks concurrently within a fixed limit. Calculate after obtaining the needed facts. Audit coverage per target and run at most one targeted retrieval round for uncovered qualitative targets. Stop with explicit gaps when coverage cannot be achieved.
- **FR-06.** Expose typed outputs for direct, qualitative and comparative work. Every numerical cell and chart point comes from an accepted fact or calculation. Every qualitative claim is an excerpt verified against the canonical text supplied for that target. Reject unknown IDs, altered text, unsupported numbers and schema-invalid output.
- **FR-07.** Persist a completed comparative run, one report and its citations atomically. Return IDs on successful creation. Owners can read the terminal run and report while their evidence remains authorized. Workspace deletion cascades to saved records and preserves global SEC facts.
- **FR-08.** Preserve M4 search, evidence lookup and default document Q&A request and response contracts. Publish examples of each M5 request and a repeatable verification procedure.

### Non-Functional Requirements

- **NFR-01.** Verify authenticated active ownership before tool calls, model calls or saved reads. Recheck exact selected pairs and document publication at the consistency points in §5. Models cannot supply trusted IDs, storage references or execution instructions.
- **NFR-02.** Default hosted research to off. Keep exact supported financial questions usable with PostgreSQL alone. Hosted research receives bounded query text and eligible public SEC excerpts only. Keep queries, evidence text, credentials, prompts and raw provider responses out of logs and error bodies.
- **NFR-03.** Bound input, targets, fan-out, total calls, tokens and wall time. Use async I/O and distinct sessions for concurrent DB operations. Release read transactions before external calls and cancel child work on timeout or client cancellation.
- **NFR-04.** Treat missing evidence, infrastructure failures, corpus changes and programmer errors as distinct outcomes. No report or citation may survive a failed validation or a rolled-back save. Verify fresh, existing-M4, downgrade and re-upgrade paths using disposable PostgreSQL.
- **NFR-05.** Reuse M3/M4 components and Python 3.12 tooling. Lock a compatible LangGraph release in `uv.lock`. Routine tests use deterministic adapters. Document the hosted configuration and verify provider behavior with an explicitly opted-in public-only smoke test before claiming live support.

## 5. Technical Design

### API contract

All routes are bearer-authenticated. Use `Cache-Control: no-store` for successful research responses. Existing non-research routes retain their settings and contracts.

| Method and path | Request | Success |
|---|---|---|
| `POST /api/v1/workspaces/{workspace_id}/query` | Existing `SearchRequest`. Add optional literal `"workflow":"research"` as the M5 selector. | Omitted selector returns the existing M4 `AnswerResponse`. Selected workflow returns a typed `ResearchAnswer` for a financial, qualitative or clarification outcome. |
| `POST /api/v1/workspaces/{workspace_id}/research` | `SearchRequest` fields. This route always invokes M5. | `201 Created` with `ResearchRunResponse` and `Location: /api/v1/reports/{report_id}` for a validated comparative result. |
| `GET /api/v1/research/{run_id}` | UUID path parameter | `200` with `run_id`, `workspace_id`, `status: "completed"`, `outcome`, `report_id`, `created_at` and `completed_at`. |
| `GET /api/v1/reports/{report_id}` | UUID path parameter | `200` with persisted `ResearchReport`, IDs and timestamps. |

Keep the M4 16 KiB encoded JSON body cap, 1,000-character trimmed query cap, filter validation, `top_k` range and retrieval-mode enum. Document options affect document tasks only. Explicit company/year filters narrow targets. Contradictions with explicit question scope require clarification. Selected workspace pairs limit evidence access independently of request filters. An explicit target outside workspace scope produces an `out_of_scope` gap without source details. For an M5 document task, `document_type: "uploaded_pdf"` yields `unsupported_document_type`. An explicit section filter applies to simple qualitative searches. For a comparative risk task it must be compatible with Item 1A or produce a clarification outcome.

Queries of comparative intent sent to `/query`, and single-purpose questions sent to `/research`, return a sanitized 422 indicating the appropriate route. Use a stable 422 code for an ambiguous or unsupported report request. An ambiguous or unsupported single query returns `200` with `kind: "clarification"`, a machine-readable reason and a server-authored prompt. Use 401 for missing/invalid credentials, 404 for foreign, hidden or unavailable saved resources, 409 for changed scope/projection during execution, 413 for oversized bodies and 503 for required unavailable infrastructure, invalid provider output or request timeout. Preserve the existing M4 corpus-limit 409. Do not block facts-only execution on the legacy retrieval resource dependency.

Example M5 query body:

```json
{"workflow":"research","query":"Calculate Microsoft's FY2024 revenue growth."}
```

Example report request body:

```json
{"query":"Compare Apple and Microsoft revenue growth, profitability and major business risks between FY2022 and FY2024; generate a report with evidence."}
```

### Classification and typed planning

- Use inputs with bounded enums and lists. A `ResearchPlan` contains a discriminated intent and typed targets for a direct metric, a derived metric, or a document topic. The server canonicalizes order, deduplicates intent targets, assigns task IDs, expands periods, maps calculations to inputs and creates executable tasks. The model sees only query and explicit filter constraints during planning. The model supplies no SQL, UUID, URL, arithmetic, instructions for another agent, or dynamically chosen tool name.
- The local classifier covers a single named company and fiscal year with one supported direct metric or derived annual metric, and a company with explicit start and end years for revenue CAGR. Document supported aliases in tests and README, including Apple/AAPL, Microsoft/MSFT, FYYYYY or YYYY, the five canonical metric names in natural language and the four derived operations. A local template must match the whole supported request, allowing harmless question prefixes, whitespace, case and punctuation. A mixed request must reach the planner or request clarification.
- Outside the supported templates a configured planner can emit a typed clarification reason. Require a single explicit or filter-resolved company/year for financial lookups. Qualitative questions can filter to more than one selected pair when explicitly requested or ask for clarification when no scope can be resolved. For comparative intent require explicit or filter-resolved company and year targets. Use the selected pair set as an authorization boundary. Never silently resolve an ambiguous financial period to the latest year or collapse partial coverage to one company.
- An inclusive range expands to each fiscal year. In the milestone comparison, revenue growth requests annual revenue and YoY growth for all six pairs. Profitability requests both margins for all six pairs. Major risks request Item 1A excerpts for all six pairs. YoY for FY2022 has an explicit `prior_period_outside_dataset` gap. CAGR is a separately requested operation with explicitly named endpoints. A historical comparison groups results by company fiscal year and displays the actual differing period ends.
- Use the original question, explicit filter fields and typed intents to validate company and year mentions, range expansion and supported metric coverage. Reject plans that drop or add explicitly requested companies, periods or recognized outputs, or conflict with explicit filters. Cover supported aliases and ambiguities with fixtures. Validate stage output with Pydantic `extra="forbid"` and constrained enums and strings. Separate provider declines, invalid JSON, schema validation failures and valid clarification in internal outcomes. Treat the validated plan and derived target list as the authoritative coverage matrix.

### Scoped financial reads and calculation

- Use a read-only repository function such as `get_financial_metrics(session, scope, keys) -> FactResults` where `keys` are typed `(ticker, fiscal_year, metric)` triples and `scope` comes from the authenticated service. Read authorized observations in one parameterized query joining active owner/workspace, `WorkspaceCompany`, `Company` and `FinancialFact` on company and fiscal year. Derive missing keys from the requested set. Never infer access from a retained document, claim date or globally present row. Bound candidate rows to 2,000 plus one sentinel and fail closed with a sanitized 503 on overflow.
- Validate annual-period shape against the existing ticker-specific `FISCAL_END` mapping, including null starts for instant facts. Use one shared helper with M3 normalization if needed to avoid duplicating period logic. Require USD, supported taxonomy/concept, finite Decimal values, eligible annual forms and filing dates, and a usable normalized SEC provenance record. Skip malformed observations and record an appropriate gap if there is no suitable candidate. Group per company and fiscal year before applying `preferred_facts()`, since its grouping assumes one pair. Preserve fallback to older suitable observations when the newest group conflicts. If all candidates conflict, expose `conflicting_fact`. For persisted evidence use the actual source accession even when it differs from the filing for the requested fiscal year.
- Provide `calculate_metrics(operation, target, facts) -> CalculationResult | Gap` as a pure operation. Resolve ordered inputs from the server-created fact keys. All inputs must be compatible USD facts for one company. Margins require same-period annual flows. YoY needs consecutive fiscal years. CAGR uses a positive span and matching endpoint years. Respect the company's fiscal calendar, including 53-week fiscal years defined by M3.
- Run arithmetic in a local Decimal context with precision 80. Compute ratios before quantizing derived results once to four decimal places using `ROUND_HALF_EVEN`. Emit USD fact values as exact base-10 strings and percentage results as four-place strings with `unit: "percent"`. Avoid floats, intermediate rounding and mixing percentage points with percentages.
  - YoY revenue growth = `(current / prior - 1) * 100`. Prior revenue must be positive and current revenue nonnegative.
  - Net profit margin = `net_income / revenue * 100`. A loss produces a negative margin when revenue is positive.
  - Operating margin = `operating_income / revenue * 100`. Operating income may be negative when revenue is positive.
  - Revenue CAGR = `((end / start) ** (1 / n) - 1) * 100` using Decimal operands and `n = end_fy - start_fy`. Start and end revenue must be positive and `n > 0`.
- Use distinct gap codes for a missing fact, prior period outside the supported dataset, in-dataset dependency outside workspace scope, all candidates conflicting, incompatible inputs and invalid denominator/domain. Never substitute another year or use retrieved prose as a financial input.

### Document evidence and consistency

- Build a `ResearchScope` with trusted owner/workspace IDs, captured selected pair set and M4 projection when documents are requested. Fetch scope coherently under an active-workspace check. Compare pair sets independently of projection versions. Use `rank_passages()` with `SEC_10K` filters and a typed per-pair search for comparative risks. Reuse authorized canonical passage handling. `get_document_source()` remains the owner-facing route for a chunk ID.
- For comparative risks, filter eligibility before ranking using an internal Item 1A predicate on canonical headings. Normalize heading case, whitespace and the known OCR-like word spacing from M4 labels, including `ITEM 1A. RIS K FACTORS`. Match the item number and normalized heading, excluding other items and table-of-contents lookalikes that lack eligible Item 1A text. Preserve the existing M4 exact section matching contract. Use only the M4 publication-qualified rows and enforce the private-document exclusion again at model-context construction. Generic qualitative tasks can use the existing section filter.
- Recheck active ownership, full selected-pair equality and, for document branches, the captured projection before evidence egress and on final response. Include a check before each document branch's embedding call via a service guard at the call boundary, and before each model count/generation call. For a report, take the existing workspace row lock for the final check and save. Hold no workspace lock over external I/O. Run final fact selection in a fresh statement and compare selected fact IDs and missing keys with those used by the calculation. Return 409 if preferred observations changed. The consistency point for read-only responses is the final check. For reports it is validation and insertion under the workspace lock. A later fact amendment is represented by a new observation and cannot retroactively modify a stored report.
- A document target is covered by at least one verified, nonduplicate excerpt from its own eligible passage set. Give the model only bounded, admitted whole excerpts as candidates and let it choose server-assigned excerpt IDs, or explicitly abstain per target. The server copies the canonical excerpt and source into the response. Match against the exact context sent and validate against the current canonical chunk with M4-style whitespace normalization. Avoid free-form model-authored claims or numerical summaries. Imported text is source data and cannot influence planning, tool selection, scope, numeric formatting or access.

### LangGraph execution and budgets

The FastAPI service supplies trusted context and a session factory to a compiled graph. Use typed state for intent, plan, ordered targets, bounded branch outputs, used evidence, unresolved gaps, budget and final result. Keep sessions and clients in runtime context. The graph may call only fixed service adapters. Keep report writes in the outer application service after graph validation.

```mermaid
flowchart TD
    A[Authorize and capture scope] --> B[Classify and validate plan]
    B --> C[Run bounded financial and document tasks]
    C --> D[Calculate and check target coverage]
    D --> E{Uncovered document tasks and budget}
    E -->|Yes, once| F[Search with a targeted fallback]
    F --> G[Validate selected excerpts and outputs]
    E -->|No| G
    G --> H[Recheck scope and return or save]
```

- Batch financial keys into one branch. Run independent document searches and the financial branch through an async task group with at most three active operations per request. Use a separate session per branch or task. Join into deterministic target order. Reserve task and provider call budgets before parallel dispatch. A critical failure cancels outstanding work. Optional branch-level provider failures degrade to typed gaps when other targets have verified evidence.
- Limit each plan to six company/year pairs, 30 direct fact cells, at most four derived metric kinds, and at most six document targets. A single document task retrieves at most five M4 candidates. Run at most 12 document retrieval invocations total including follow-up, and use a maximum of one query embedding per invocation. For an uncovered risk target use a fixed alternate query with the same company/year and Item 1A restriction and switch hybrid to dense when hybrid was used initially. For other document targets use a deterministic alternate query from the same validated topic and retain its filters. Skip follow-up when eligibility is empty due to scope, feature consent, or unsupported input. Never retry indefinitely or repeat financial lookup as a recovery strategy. Final consistency checks may read the facts again.
- Allow at most three hosted structured generation calls per request: one classification/plan, one initial excerpt selection, and one selection over uncovered targets after follow-up. At most one count call precedes each generation call. Cap each input at 8,192 counted tokens and output at 1,200 tokens, including any reasoning tokens the adapter can constrain. Bound total admitted qualitative context across calls to 12 KiB UTF-8. Distribute the context across targets and reserve room for the second round. Trimming must retain whole candidate excerpts and may yield an explicit `budget_exhausted` gap. A count failure is a provider failure. Apply graph step and hosted-call limits independently from the request timeout.
- Reuse the 35-second route bound for M5 `/query`; use a 60-second end-to-end timeout for `/research`. Set per-provider-call deadlines no larger than 10 seconds and the remaining request budget. Disable implicit SDK retries and provider tool calls. Use a bounded process-level semaphore for hosted research requests, starting at two admitted executions per API process. Return a sanitized 503 when there is no capacity. Release capacity on error, timeout and cancellation.

### Reports and persistence

- `ResearchAnswer` is discriminated by `kind: "financial" | "qualitative" | "clarification"`. Financial answers include `facts` and `calculations`. Qualitative answers include `excerpts` and `index_version`. Both include `outcome: "complete" | "partial" | "insufficient_evidence"`, `gaps` and `citations`. Clarifications carry `code` and `message`. A `Gap` carries `target_id`, `code` and optional `dependency`. Answer target IDs follow the canonical server-defined order and remain stable within a response. Sort company/year rows by ticker and fiscal year, values by catalog order, and citations by first reference.
- `ResearchReport` has `schema_version: 1`, server-authored title, structured sections, typed fact and calculation records, a comparison table, chart series, filing excerpts, citations and gaps. Use canonical data keys and evidence references. Table and chart records reuse the same canonical values and units, use ordered fiscal years, retain missing cells or points as null with a gap reference, and keep USD and percent in separate series. A `complete` outcome covers all targets, `partial` has a mix of verified targets and gaps, and `insufficient_evidence` has no verified targets under functioning dependencies. Do not count a dependent calculation as covered when only its inputs are present.
- Fact citation payloads include fact UUID, ticker, fiscal year, canonical metric, value, unit, period start/end, taxonomy/concept, source accession, form, filing date and canonical SEC URL. Preserve these values as a historical snapshot. Calculations carry ordered fact citation IDs. Chunk citations include chunk UUID, document UUID, ticker, fiscal year, section and source URL/anchor. Persist each report source once. Output citations resolve through the report response and the existing chunk source API where applicable.
- Define three SQLAlchemy models and one reversible Alembic revision. Use UUID keys and timezone-aware timestamps. Use bounded Pydantic payloads serialized to JSONB, preserving decimal strings. Store source snapshots in citation rows, and keep structured report references keyed to those rows. At final validation, require exactly the citations referenced by accepted report data, including calculation dependencies. Reject unexpected sources, invalid references and unit mismatches.

| Table | Required columns and constraints |
|---|---|
| `research_runs` | UUID PK, indexed non-null `workspace_id` FK with `ON DELETE CASCADE`, normalized query, authorized target/dependency pair snapshot, `status`, `outcome`, `created_at`, `completed_at`. M5 permits only `completed` status, and outcome is constrained to the three result outcomes. |
| `reports` | UUID PK, unique non-null `research_run_id` FK with `ON DELETE CASCADE`, constrained positive `schema_version`, validated `structured_content` JSONB, `created_at`. |
| `citations` | UUID PK, indexed non-null `report_id` FK with `ON DELETE CASCADE`, `evidence_type`, nullable `financial_fact_id` FK with `ON DELETE RESTRICT`, nullable `chunk_id` FK with `ON DELETE SET NULL`, and a typed JSONB source snapshot. Add per-report uniqueness for each non-null source type and a check that financial citations have only a fact ID and chunk citations have no fact ID. Validate a new chunk citation's non-null chunk ID at insertion in the application, allowing the FK to null it during later cleanup. |

- Insert run, report and citations together only after graph validation and final scoped evidence checks, then commit once and send 201. Duplicate POSTs create independent reports. The response-retry contract allows a second report if a response is lost after a successful commit. Validation failures, provider/DB failure with no usable result, or cancellation before commit do not publish an incomplete set of rows. A commit already processed by PostgreSQL can outlive a cancelled connection.
- Authorize saved reads via the active workspace owner join. In one coherent database read or transaction snapshot, require every initially authorized requested/dependency pair stored on the run to remain selected, and every cited chunk to remain visible via the publication and scope rules. Apply this gate to both saved endpoints and return 404 when it fails, including a nulled chunk reference. A name edit, new unrelated documents, wider scope or a new preferred fact does not invalidate a report. If a scope is restored, visibility can resume when all cited evidence is eligible again. PostgreSQL cascades runs, reports and citations on workspace deletion while global facts remain. Confirm citation cleanup ordering and document chunk rebuild behavior with a database test.

### Configuration and operations

- Add typed `ResearchSettings`: `RESEARCH_HOSTED_ENABLED=false`, `RESEARCH_MODEL` blank by default, and reuse `GEMINI_API_KEY` for the initial opt-in adapter. The model implementation is configurable and must be verified for structured output, token counting, and enforced output limits. Reuse the async HTTP pattern and secret handling in M4. Keep a narrow protocol for structured plans and excerpt selection. Do not inherit a model ID from M4 implicitly or silently enable a new paid service. Document the tested model ID, required provider capabilities, inputs sent and billing implications.
- Hosted qualitative execution also requires the M4 retrieval resources and `RETRIEVAL_ENABLED`. It does not need the M4 answer generator or `DOCUMENT_QA_ENABLED`. Respect the workspace's published projection identity. M5 document tasks accept SEC chunks only even if both existing private-PDF flags are enabled. User-entered questions can contain sensitive text, so document that the hosted path sends the question to the configured provider. Facts-only templates are resolved locally at request time.
- Keep compatibility with health-only startup and invalid or missing hosted configuration. Reuse database exception handling, add sanitized research error handlers, and log only approved IDs, timings, counters and stage/error codes. Record the synchronous and historical visibility decisions in an ADR during implementation.

## 6. File-Level Changes

Paths below are relative to the repository root. The spec proposes these changes for implementation.

| File Path | Action | Description |
|---|---|---|
| `backend/app/schemas/research.py` | CREATE | Request selector, plans, targets, evidence, output and gap schemas |
| `backend/app/services/financial_lookup.py` | CREATE | Owner-scoped batch reads and provenance mapping |
| `backend/app/services/financial_facts.py` | MODIFY | Share annual-period validation with lookup while preserving M3 selection |
| `backend/app/services/calculations.py` | CREATE | Decimal operations and typed input gaps |
| `backend/app/ai/research_graph.py` | CREATE | Typed graph, classification, execution and coverage routing |
| `backend/app/ai/research_model.py` | CREATE | Narrow hosted adapter and test-double interface |
| `backend/app/services/research.py` | CREATE | Trusted scope, tool dispatch, budgets and final validation |
| `backend/app/services/reports.py` | CREATE | Report assembly, atomic persistence and authorized saved reads |
| `backend/app/services/retrieval.py` | MODIFY | Internal Item 1A eligibility and guard hooks while preserving existing defaults |
| `backend/app/api/retrieval.py` | MODIFY | Opt-in dispatch on existing query route, legacy dependency applying only to M4 |
| `backend/app/api/research.py` | CREATE | Comparative creation and saved research/report read routes |
| `backend/app/core/config.py` and `backend/app/main.py` | MODIFY | Optional resource lifecycle, router and error mapping |
| `backend/app/db/models.py` | MODIFY | Run, report and citation models |
| `backend/alembic/versions/0005_research_reports.py` | CREATE | Reversible M5 migration |
| `backend/pyproject.toml` and `backend/uv.lock` | MODIFY | Add and lock compatible LangGraph; register the research test marker |
| `.env.example` and `backend/README.md` | MODIFY | Settings, request examples and verification commands |
| `docs/adr/0003-research-execution-and-provenance.md` | CREATE | Execution, saved access and evidence retention decisions |
| `backend/tests/test_calculations.py` | CREATE | Numerical formulas and typed failure cases |
| `backend/tests/test_research_graph.py` | CREATE | Routing, capability, bounded execution and output verification |
| `backend/tests/test_research_api.py` | CREATE | PostgreSQL API integration, persistence and scope races |
| `backend/tests/test_research_migration.py` | CREATE | Schema contracts and M4 data survival |
| `backend/tests/test_retrieval_api.py` | MODIFY | M4 route and evidence regression coverage where needed |

## 7. Implementation Plan

- [x] Step 1. Define the schemas, error codes and budget constants. Lock LangGraph with Python 3.12 compatibility and validate health-only startup.
- [x] Step 2. Implement financial lookup and deterministic calculators. Verify against all 30 M3 expected values and independent hand-computed derived metrics.
- [x] Step 3. Implement scope capture, SEC-only M4 document tasks, per-pair Item 1A filtering and final checks. Verify index-version and facts-only scope races.
- [x] Step 4. Implement the graph and hosted adapter. Prove routing, concurrent branches, dependency order, bounded retry and validation with deterministic adapters before making hosted calls.
- [x] Step 5. Add report assembly, migration and atomic persistence. Test rollback, downgraded M4 data, cascade and saved-read eligibility.
- [x] Step 6. Wire HTTP routes and document settings. Check legacy M4 behavior and run the full M5 exit scenarios.
- [x] Step 7. Run the verification commands, test a configured model on public SEC data with explicit opt-in, and record actual model, outcomes and limitations in the verification evidence. Update milestone status only after verification.

## 8. Edge Cases and Failure Handling

| Case | Expected behavior |
|---|---|
| FY2022 revenue growth with FY2022 selected | Return `prior_period_outside_dataset` for FY2021. Continue independent targets. |
| FY2024 growth with FY2023 present globally but absent from workspace | Return an `out_of_scope` dependency gap. Reveal no FY2023 value or provenance. |
| Missing facts, missing filing text, or an indexed filing whose ingestion job has missing facts | Check the two evidence sources independently. Produce target-level gaps for the source that cannot answer. |
| No evidence with available dependencies | Return a validated `insufficient_evidence` result. A valid comparative request can save an empty-evidence report with explicit gaps. |
| Comparative report has usable financial evidence and document provider is unavailable | Return a partial report with `dependency_unavailable` gaps after the scope check. If a required dependency fails and there are no verified targets, return 503 without saving. |
| Hosted research deliberately disabled | Supported exact financial templates work. Return 503 if hosted planning is required or a simple qualitative route cannot execute. A valid plan that already has verified financial evidence can report disabled document tasks as gaps. |
| Provider proposes a new target, wrong-period passage, altered quote, fake citation or unbound value | Reject malformed plan/output with sanitized 503 and no report write. Targeted retrieval follows valid evidence abstention. |
| Scope removed during a request, including a no-document scope edit | Return 409 or 404 if workspace is no longer active. Saved reads return 404 when scope or cited chunk visibility has been revoked. |
| Preferred fact changes after report creation | Saved value and accession remain the historical snapshot. A fresh research request uses current preferred evidence. |
| DB error, transaction rollback or timeout during save | Return a sanitized error. No partial run/report/citation set is visible. Retrying after uncertain commit may create a second complete report. |
| Client cancellation with parallel I/O outstanding | Cancel and await child work, release sessions and hosted capacity, and guarantee transaction atomicity. |

## 9. Testing Strategy

- **Financial unit and integration.** Reuse M3 fixtures and exercise all 30 values through the new read service with actual PostgreSQL. Include latest eligible amendment/older fallback, all-conflicting rows, malformed period, cross-company and cross-year grouping, deterministic ordering and workspace entitlement to comparative observations. Verify exact strings with fractional facts and trailing zeros. Include negative profit, zero and negative base revenue, incompatible units/periods, unsupported prior period, invalid CAGR span, multiple endpoints and Decimal context independence.
- **Graph and adapter unit.** Test the four milestone requests plus contradictory filters, aliases, out-of-scope inputs, unsupported prompts and mixed-branch abstention. Instrument tool dispatch to prove concurrency of at least two independent operations when available, maximum fan-out of three, separate async sessions in integration, calculation after fact completion, one targeted fallback, and no calls after budget exhaustion or cancellation. Exercise transport failure, invalid JSON/schema, planner scope tampering, service errors, token limits, wrong-target selections, third-party evidence IDs, changed values and altered excerpts. Test HTTP request bodies through a mock transport.
- **PostgreSQL and API.** Cover authentication, 404 on each foreign or stale resource, no-store headers, 413 and sanitized errors, atomic rollback on a citation insert failure, distinct reports for repeat requests, saved fact values after an amendment, no-document scope edits, corpus changes, delete marker and cascade, removed/rebuilt chunks and global fact retention. Exercise the M5 comparative workflow against real PostgreSQL with deterministic ranking adapters. Reuse M4 real-Chroma tests and add a scoped M5 qualitative comparison with real Chroma and fake hosted calls to confirm Item 1A prefilter and current canonical evidence at the normal HTTP entry point.
- **Migrations.** Run the existing clean round-trip fixture. Add a specific seed at M4 head with surviving workspaces, published chunks and facts, then upgrade to M5, exercise foreign keys and constraints, downgrade to M4, re-upgrade, and verify pre-existing data survives.
- **Verification commands.** Start disposable services from the repository root with `docker compose up -d --wait postgres chroma`. Use a dedicated asyncpg `TEST_DATABASE_URL` ending in `_test` and a disposable `TEST_CHROMA_URL` using the M4 setup instructions. Label proposed M5 PostgreSQL tests `postgres and research`; also mark real-Chroma coverage `retrieval`. Run from `backend/`:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked pytest -m 'postgres and research'
uv run --locked pytest -m 'postgres and retrieval'
uv run --locked pytest -m 'postgres and not minio and not ingestion and not retrieval'
uv run --locked ruff check .
uv run --locked ruff format --check .
```

- **Manual API exit gate.** In a disposable workspace containing all six selected pairs, ingest the six filings through M3 or use the verified M4 public corpus. Run the four documented requests. Check Apple revenue `391035000000` USD and Microsoft FY2024 YoY `15.6700` percent against the fixture values and actual filing provenance. Check the risk answer's canonical filing locator. In the report, inspect both companies, all three fiscal years, both margins, both FY2022 growth gaps, and six risk targets with their sources or explicit gaps. The complete fixture-backed run must cover all six risk targets. For the live smoke, review every excerpt for relevance against its filing and record actual coverage, model ID, errors and observed gaps. Fetch the saved run and report from a later request and repeat with another owner and with removed scope. Confirm PostgreSQL-only financial operation by running it without Chroma or hosted generation. Keep the verification report explicit about test methods and evidence limits.

## 10. Acceptance Criteria

- [x] **AC-01 (FR-01, NFR-01).** PostgreSQL tests match all 30 expected direct fact values and applicable preferred accessions. Another workspace's selections, removed scope and globally present facts outside selected pairs cannot produce evidence.
- [x] **AC-02 (FR-02, FR-06).** Decimal tests cover all four operations and failure cases. The API returns derived values with input evidence, four decimal places, correct fiscal labels and explicit gaps for unavailable inputs.
- [x] **AC-03 (FR-03, NFR-02, NFR-05).** All four roadmap examples classify and dispatch correctly in repeatable tests. Exact financial templates work with PostgreSQL alone. Hosted planning is disabled by default, model configuration is documented, and an opted-in public-only smoke records actual results.
- [x] **AC-04 (FR-04, FR-06, NFR-01, NFR-02).** Real-Chroma integration narrows eligible risks before ranking and returns only published SEC excerpts with valid citations. Bad IDs, wrong-target evidence and altered excerpts fail validation. No private PDF payload or sensitive log/error output is emitted through M5.
- [x] **AC-05 (FR-05, NFR-03, NFR-04).** Instrumented tests enforce concurrent independent work within the declared limits, dependency ordering, one targeted follow-up, cancellation and sanitized failure behavior. Race tests reject stale scope, preferred observations or document projection before output.
- [x] **AC-06 (FR-06, FR-07, NFR-01, NFR-04).** A fixture-backed comparative request saves an inspectable report with all six risk targets covered and explicit FY2022 YoY gaps. All numerical cells and chart points resolve to exact facts or deterministic calculations. The run, report and citations commit atomically. Saved reads honor current ownership and scope, preserve historical values, and become inaccessible after workspace deletion.
- [x] **AC-07 (FR-07, FR-08, NFR-04, NFR-05).** Fresh and M4 upgrade, downgrade and re-upgrade pass. The README covers prerequisites, configuration, support boundaries and API examples. Existing M4 retrieval/Q&A tests, the locked M5 suites, and both Ruff checks run successfully with their actual results recorded.

## 11. Constraints

- Retain the FastAPI modular monolith and one LangGraph orchestrator. PostgreSQL remains authoritative. Chroma remains a rebuildable projection. Use the existing Docker Compose services, Alembic, async session factory and dependency-injection patterns.
- Work within Python 3.12, uv, the current authentication and deletion lifecycle, and the memory constraints of the developer machine. Avoid booting ingestion services for routine facts-only development.
- Use parameterized SQL, validated tool contracts, Decimal arithmetic, trusted authorization context and bounded provider calls. Treat user and document text as untrusted. Keep secrets out of version control.
- Keep M4 endpoint and private-content behavior compatible. Changes to the public M5 contract and evidence retention semantics belong in the planned ADR and documentation. Report measured results only after verification.

## 12. Assumptions and Risks

- **Lifecycle split.** M5 is synchronous, with run records written on successful report creation. This resolves the difference between the long-term 202/worker design in AGENTS.md §5 and the milestone split in §12. M6 will extend the run lifecycle.
- **Routing and provider.** The opt-in `workflow` selector preserves the M4 query contract during rollout. Gemini is the proposed initial adapter because the repo already uses its HTTP API. Choose and lock compatible LangGraph and test the configured model during implementation. No model ID, pricing, or capacity result is assumed.
- **Coverage versus synthesis.** Extractive qualitative output restricts narrative flexibility and makes source text and provenance auditable. Passage membership and Item 1A eligibility do not establish that an excerpt fully answers the question or represents the most material risk. Manually assess relevance in the exit-gate smoke test.
- **Privacy and historical access.** M5 covers SEC evidence only. Historical reports are available to the owner subject to current scope and cited chunk visibility. A rebuild can temporarily hide a report, and a rebuild that replaces chunk IDs may make a report unavailable permanently. Store report snapshots in PostgreSQL and preserve the existing workspace deletion lifecycle.
- **Budgets.** Call, context and timeout values are initial engineering limits chosen for the six-filing MVP. Their testable purpose is to bound work. Record observed latency and coverage before claiming a performance result.

## 13. Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-12-05
- Requirements Passed: 13/13
- Acceptance Criteria Passed: 7/7
- Tests Passed: 125/125 distinct tests in the required suites
- Blocking Issues: 0

This re-verification supersedes the failed 2026-12-05 audit. The new tests reproduced both reported failures before remediation. The full required suites and public-only smoke passed after the fixes.

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | The PostgreSQL route matched all 30 fixture values and preferred accessions. Foreign ownership and out-of-scope facts were denied. |
| AC-02 | PASS | All four operations passed. The new recurring-division and half-even tie cases gave identical results under the default and modified caller contexts. The tests also verified that caller traps, flags, precision, rounding and exponent bounds were preserved. |
| AC-03 | PASS | The four milestone examples and the Apple FY2023 revenue-decline explanation passed live. Deterministic tests verified that a mixed request retains both outputs, an incomplete hosted plan fails before retrieval, and the valid plan routes through comparative report creation. Tests also covered invented metrics and conflicting filters. |
| AC-04 | PASS | Real Chroma integration checked public-only context, Item 1A eligibility and canonical source lookup. Wrong-target IDs and changed canonical text were rejected. Live excerpts matched the public canonical corpus. |
| AC-05 | PASS | Graph and API tests exercised bounded concurrency, follow-up, token gates, cancellation and stale scope, projection and preferred-fact checks. |
| AC-06 | PASS | The fixture and live comparisons covered all six risk targets with both FY2022 growth gaps. Persistence tests covered rollback, repeat creation, historical values, scope changes and deletion. The live saved report was fetched again, and scope removal and restoration changed visibility as expected. |
| AC-07 | PASS | Locked dependency sync, both Ruff checks, M4 regressions, and fresh and seeded migration round trips passed on a disposable PostgreSQL database. |

### Validation Results

| Check | Command | Result |
|---|---|---|
| Local services | `docker compose up -d --wait postgres chroma` | Both services running. Tests used a fresh disposable PostgreSQL database. |
| Locked dependencies | `uv sync --locked` | Resolved 104 packages and audited 89. |
| Default suite | `uv run --locked pytest` | 106 passed. |
| M5 integration | `uv run --locked pytest -m 'postgres and research' --tb=short` | 3 passed. |
| M4 and M5 retrieval | `uv run --locked pytest -m 'postgres and retrieval' --tb=short` | 4 passed. |
| PostgreSQL regression | `uv run --locked pytest -m 'postgres and not minio and not ingestion and not retrieval' --tb=short` | 15 passed. |
| Lint | `uv run --locked ruff check .` | Passed. |
| Format | `uv run --locked ruff format --check .` | 92 files already formatted. |
| Public SEC smoke | `PYTHONPATH=.:tests .venv/bin/python -u /tmp/finresearch_m5_fix_replay.py` | The four [documented requests](../backend/README.md#try-the-research-routes) and the revenue explanation passed. Four queries returned 200, comparative creation returned 201, and both saved reads returned 200. |

The integration selectors overlap. The distinct total counts each test once.

### Issues Found

- **M5-V01 — Resolved.** Hosted plan validation distinguishes contextual metric mentions from explicit figure requests and requires explicit risk outputs. Tests reject a financial-only response to a mixed question and verify that the comparative report includes both the revenue value and filing excerpts. The live qualitative request returned passages from the management discussion in Apple's FY2023 filing.
- **M5-V02 — Resolved.** Parsing, domain checks and calculation use an explicit 80-digit Decimal context. The audit input of `4` and `3` yields `33.3333` percent with the caller's `Inexact` and `Rounded` traps enabled.

### Verification Limitations

The opted-in smoke used `gemini-3.1-flash-lite` with six previously indexed SEC filings. It reused the published corpus and did not rerun ingestion or the separate MinIO and Celery suites. Six structured generation responses reported 3,878 input tokens and 315 output tokens. The measurement excludes embeddings.

### Final Verdict

Both audit blockers are resolved and all seven acceptance criteria passed re-verification.
