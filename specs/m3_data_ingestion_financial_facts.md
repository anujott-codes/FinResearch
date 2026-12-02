# M3 — Data ingestion and financial facts

## Metadata

- Task: m3_data_ingestion_financial_facts
- Status: COMPLETED
- Created: 2026-12-02
- Dependencies: Completed M1 and M2, PostgreSQL 17, private MinIO or S3 storage, Redis broker, Celery worker, Chroma HTTP server, and a configured embedding adapter.

## 1. Objective

Ingest the annual 10-Ks and five direct financial metrics for the AAPL and MSFT fiscal years selected in a workspace (FY2022–FY2024). Index filing content and selected private PDFs in the workspace's Chroma collection. Let the workspace owner start ingestion and poll durable job outcomes. A fixture-driven run for both companies and all three years must establish six stored and indexed filings, expected financial facts and provenance, repeatable identities, and recovery from partial failure.

## 2. Current State

- M1 and M2 are marked completed in the checked-in specifications. The latest migration is `backend/alembic/versions/0003_workspaces_documents.py`. It seeds AAPL and MSFT and creates workspaces, their company/year pairs, and documents. `backend/app/db/models.py` already defines `Workspace.index_version`, `Workspace.deletion_started_at`, and optional company, fiscal year, URL, and accession fields on `Document`.
- The routes in `backend/app/api/workspaces.py` and `backend/app/api/documents.py` use the `Owner` and `Database` dependencies from `backend/app/api/dependencies.py`. `app.services.workspaces` provides `active_workspaces`, `lock_workspace`, and `require_active_workspace`. `patch_workspace` replaces scope under the workspace row lock. `delete_workspace` commits a deletion marker before removing objects and deleting the database row.
- `store_pdf` in `backend/app/services/documents.py` reserves a key before writing and commits `uploaded` after object storage succeeds. `list_documents` and `DocumentResponse` currently expose uploaded PDFs only. The upload checks file size and PDF markers, so parser success needs its own state.
- `ObjectStorage` and `S3Storage` in `backend/app/services/storage.py` support PUT and DELETE. `infra/minio/bootstrap.sh` grants those object permissions under `workspaces/*`. The PDF parser will need bounded object reads. The M2 storage lifecycle is recorded in `docs/adr/0001-private-document-storage.md`.
- Compose provides PostgreSQL and opt-in MinIO. The backend uses async SQLAlchemy with an API lifespan in `app.db.session`. Redis, Celery, Chroma, ingestion routes, parsers, chunks, and fact tables are absent. HTTPX is currently a development dependency. Tests use PostgreSQL and MinIO markers, with a disposable `_test` database fixture that runs Alembic and checks for schema drift.

## 3. Scope

### In scope

- SEC discovery and cached fetches, original 10-K storage, normalized XBRL facts with provenance, fixture-first validation, and an opt-in live verification procedure.
- Explicit workspace ingestion, polling, durable jobs, bounded retries and reconciliation, and workspace readiness.
- Filing HTML and opt-in PDF extraction, deterministic chunking, batch embeddings, Chroma HTTP indexing, and lifecycle changes needed for workspace scope and deletion.

### Out of scope

- Search and Q&A endpoints, BM25, RRF, reranking, retrieval benchmarks, derived metrics, LangGraph, reports, SSE, and frontend work.
- Companies and target fiscal years outside the existing catalog, OCR, advanced table or chart interpretation, a shared public vector corpus, generalized task orchestration, and cloud deployment.

## 4. Requirements

### Functional requirements

- **FR-01** — Discover one original annual 10-K per requested company/year from SEC submissions and store its exact bytes privately. Persist filing form, accession, report date, filing date, canonical archive URL, content type, size, and SHA-256.
- **FR-02** — Persist exact USD revenue, net income, operating income, total assets, and total liabilities from Company Facts. Validate period, form, filing identity, unit, and concepts. Preserve comparative filings, amendments, and restatements. Select a deterministic preferred fact and surface missing or conflicting candidates.
- **FR-03** — Expose owner-only ingestion start and job polling. Persist jobs before publication. Repeated requests and duplicate task deliveries for the same target must converge on one durable job, one original per filing identity, and one set of eligible chunks and vectors.
- **FR-04** — Extract readable filing sections and basic tables and extract text from explicitly selected, already uploaded PDFs. Persist bounded chunks with stable IDs, parser and chunker versions, section or page locators, and document provenance.
- **FR-05** — Batch-embed chunks through a typed adapter and upsert explicit embeddings into a centralized Chroma HTTP server, with one collection per workspace. Publish indexed state and advance the eligible corpus version only after required writes succeed.
- **FR-06** — Expose repository-backed job, document and workspace outcomes. Reconcile publish failures and stale jobs, retry transient failures within a finite budget, report permanent failures, and clean up originals and vectors on workspace deletion.

### Non-functional requirements

- **NFR-01** — Enforce ownership and current scope before accepting work, exposing job results, accessing private inputs, or publishing index changes. Validate SEC URLs, cap fetched and parsed content, and restrict object reads and logging. Hosted PDF embeddings require explicit configuration.
- **NFR-02** — Use PostgreSQL as the authority, keep Redis disposable for cached SEC responses, and make incomplete indexes ineligible. Handle broker outage, worker loss, duplicate delivery, partial writes, scope edits, and concurrent deletion without exposing partial or cross-workspace data.
- **NFR-03** — Use Python 3.12, typed settings, migrations, a committed uv lockfile, and opt-in loopback-only local ingestion services. Keep default health/auth and M2 upload flows usable without Redis, Chroma, SEC, or embedding credentials. Use fixtures and an injected deterministic embedder in routine tests.

## 5. Technical Design

### API and job states

| Route | Contract |
|---|---|
| `POST /api/v1/workspaces/{workspace_id}/ingest` | An omitted body or `{}` starts the workspace's full selected SEC scope. Accept optional `include_sec` (default `true`) and `document_ids` (default `[]`, up to 20 unique uploaded PDF UUIDs). Use `include_sec: false` for PDF-only runs and require at least one target. Validate the whole request before writing jobs. Return 202 and `{"jobs": [...]}` with current summaries. |
| `GET /api/v1/jobs/{job_id}` | Return the same job summary using a join scoped to the active workspace and current owner. Include job ID, workspace ID, target kind, ticker/year or PDF ID, linked document ID when available, status, attempt count in the current generation, timestamps, nullable sanitized error code, missing metric list, and conflict warnings. |
| `GET /api/v1/workspaces/{workspace_id}/documents` | Retain pagination and the existing PDF fields and upload status. Add a typed filing variant and an additive `ingestion_status` field. Include stored, currently scoped filings and uploaded PDFs, including those with failed ingestion. Job polling covers failures before a filing original is stored. |

Use 401 for missing/invalid auth, 404 for missing, foreign, hidden, or ineligible PDF/job targets, and 422 for malformed input. Serve private responses with `Cache-Control: no-store`. If ingestion is disabled or a requested target lacks necessary configuration, return 503 before creating jobs. If Redis publication fails after commit, leave affected jobs `queued`, return 202 with their IDs, and expose a sanitized pending-publication code until dispatch or claim. Preserve 201 upload behavior and its response shape. Ingestion starts on explicit request.

Use one logical job per workspace and SEC company/year or workspace and PDF ID. A POST reuses active and successful jobs. A POST explicitly restarts a failed job only after validation, budget reset and a new dispatch generation. Publication and claim use job ID and generation; a processing claim also has an attempt token. Jobs transition `queued → processing → succeeded` or `failed`. Transient errors with attempts remaining return the job to `queued` with `next_attempt_at`. Set observable attempt/finish timestamps and stable codes such as `sec_unavailable`, `missing_facts`, `unsupported_pdf`, and `index_unavailable`.

### SEC discovery and financial normalization

Reuse the CIKs in `Company`. Join the SEC submissions columns by row, validate metadata, and, when necessary, load the historical submissions file named by validated SEC metadata. Resolve the original 10-K by exact report end and form, with earliest filing date then accession as the stable tie-break. Use this fixed calendar for target periods. The first date in each row is the preceding fiscal year end used to derive the FY2022 start.

| Company | Preceding end | FY2022 end | FY2023 end | FY2024 end |
|---|---|---|---|---|
| AAPL | 2021-09-25 | 2022-09-24 | 2023-09-30 | 2024-09-28 |
| MSFT | 2021-06-30 | 2022-06-30 | 2023-06-30 | 2024-06-30 |

Fiscal calendar references. [Apple FY2022 Form 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019322000108/aapl-20220924.htm), [Apple FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm), [Microsoft FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/789019/000095017024087843/msft-20240630.htm).

Build HTTPS URLs internally for `data.sec.gov` submissions and Company Facts and `www.sec.gov` filing archives. Validate CIK, accession, historical-filename and primary-document components against their expected formats, with safe filename basenames and no separators or traversal segments. Disable redirects. Validate payload shape, returned identity where available, and HTML content before storing. Use a descriptive User-Agent with a contact, bounded streaming and timeouts, and a Redis-backed limiter shared across SEC hosts and worker processes (default at most two requests per second per deployment, including retries). Use a bounded, versioned cache for submissions and facts keyed by endpoint/CIK with a default 24-hour TTL. Treat cache misses or failures independently of durable state. On limiter failure defer uncached requests. Honor `Retry-After` for 429 responses and retry eligible timeouts, network failures and 5xx responses with jitter and a finite budget. Treat blocked access, missing filings, and invalid payloads as explicit errors. Recheck SEC guidance before live use. [EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces), [SEC Developer Resources](https://www.sec.gov/about/developer-resources), [SEC fair access](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).

Start with the following explicit `us-gaap` concepts. Validate them and any company-specific aliases against source-backed fixtures before accepting the mapping.

| Metric | Ordered concept candidates | Period |
|---|---|---|
| `revenue` | `RevenueFromContractWithCustomerExcludingAssessedTax`, `Revenues`, `SalesRevenueNet` | Duration |
| `net_income` | `NetIncomeLoss` | Duration |
| `operating_income` | `OperatingIncomeLoss` | Duration |
| `total_assets` | `Assets` | Instant |
| `total_liabilities` | `Liabilities` | Instant |

Decode numeric JSON values without a binary-float intermediate. Require duration facts to match both boundaries, with the start one day after the preceding fiscal end, and instant facts to match the end with no start. Match USD observations to a known 10-K or 10-K/A submission accession, form, and filed date for that issuer. Require the filing's report end to be on or after the fact period end and its filing date to be after the report end. A later annual report may contribute an observation for an earlier period, even if the report's own fiscal year is outside the target range. An amendment contributes only when it contains a valid fact. Use actual dates to assign fiscal year. [Apple FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm), [Microsoft FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/789019/000095017024087843/msft-20240630.htm).

Deduplicate identical observations. Persist distinct values and filing identities. Among usable observations, prefer the most recent `filed_at`, then concept order, then accession as a stable tie-break. Conflicting values within the same accession, concept, unit and period are ambiguous. Retain their provenance, exclude that candidate from preference and report the conflict. An eligible older candidate can provide coverage with a conflict warning. A missing preferred fact makes the SEC job fail with explicit coverage gaps, even if its document is indexed and available as qualitative evidence. Reuse that document's index on retry when the bytes and indexing configuration match.

### Persistence

Add one Alembic revision after `0003_workspaces_documents`. Keep existing documents and storage semantics, with nullable SEC metadata and `ingestion_status` backfilled/defaulted to `not_requested` for existing PDFs. Use timezone-aware timestamps, foreign keys, and explicit state checks.

| Table | Additions and invariants |
|---|---|
| `documents` | Add filing form, report and filed dates, ingestion status and index configuration identity. A partial unique constraint identifies a filing by workspace, company, and accession. Source metadata is required for SEC rows and optional for legacy uploads. Generate keys from workspace/document IDs. Reserve the SEC row and key before the original PUT, then set storage status to `stored`. Keep an uncertain PUT's reservation for retry/deletion. |
| `ingestion_jobs` | UUID, workspace FK, target kind and either company/year or PDF ID, optional linked document ID, state, generation, attempt token, attempts, retry/lease/publication timestamps, safe error and coverage details. Use target-specific unique constraints, same-workspace document and PDF references, and indexes for pending, stale and owner-scoped reads. Cascade with workspace deletion. |
| `financial_facts` | Company FK, canonical metric, taxonomy/concept, exact PostgreSQL NUMERIC value, USD unit, fiscal year, period start/end, form, accession, filed date and JSONB provenance including the Company Facts and source filing URLs. Use a uniqueness rule that treats null instant starts as equal and includes value so conflicting source observations remain auditable. Index company/metric/period and filed date. Public facts are shared across workspaces. |
| `document_chunks` | Deterministic UUID, document FK with cascade, position, content, hash, locator, section and parser/chunker/configuration identity. Use a unique constraint on document, index configuration and position. Canonical chunks live in PostgreSQL. Eligibility requires an active workspace, current scope, indexed document and its published configuration. |

Downgrade to M2 must discard M3 jobs, chunks, facts and filing metadata/rows, while preserving existing users, workspaces and PDF originals and rows. Reset M3-derived workspace readiness/version. Document a quiesced downgrade procedure to inventory and remove M3 filing objects and workspace vector collections before losing DB metadata. Reuse the M2 runbook for uncertain storage operations and update its preserved-status rules.

### Worker and cross-store lifecycle

- Publish only after commit. Pass only identifiers in Celery messages and use bounded publication timeouts off the API event loop. Configure late acknowledgements and worker-loss redelivery. A duplicate or obsolete message must be a no-op once inspected under the workspace lock. Give each task its own database sessions and process-local lifecycle. Keep blocking parsing and client calls in workers or offload them. Use a bounded task lifetime and an attempt lease longer than the hard task timeout. Keep worker concurrency at one initially.
- For transient failure, commit the retry schedule before arranging delayed Celery delivery. Supply a bounded, repeatable operator command `python -m app.workers.reconcile` to republish due, stale unclaimed jobs and requeue expired processing jobs with remaining budget. Expired jobs without budget become failed. Serialize state transitions under the same workspace lock as API writes, use a new token for each claim, and make a stale attempt incapable of publishing. A task delivered before `next_attempt_at` cannot claim work. Document how to run reconciliation after a worker or broker restart. Keep PostgreSQL as the authority for state and retry count.
- Resolve and download the filing or read the exact stored PDF and verify its size and SHA-256. If EDGAR returns different bytes for an existing accession, preserve the reserved or stored identity and report the mismatch for reconciliation. Extend the existing storage protocol with a bounded get and ensure the SDK response closes. Grant `s3:GetObject` only on the existing workspace prefix for the M3-capable app identity. Workers obtain keys only from authorized database records.
- Parse HTML with network access disabled, skipping hidden inline XBRL, scripts and styles. Preserve heading order and available section anchors. Keep simple table header and unit context with rows; repeat headers when splitting tables. For PDFs retain one-based page references and reliable table context where available. Fail on unsupported/encrypted/corrupt or wholly textless input. Bound SEC compressed/decompressed payloads, PDF pages, extracted text, chunk counts, and provider batches. Document and test finite settings.
- Chunk deterministically within section or page boundaries with a configured size and overlap. Derive UUIDs from document ID, original hash, parser/chunker/embedding configuration identity and position. Commit canonical chunks before vector upserts. Embed outside the workspace lock in bounded batches. Validate output count, dimensions and finite values. Upsert vectors with chunk IDs and relevant scalar metadata (workspace, document, type, section, locator, version and company/year where present). Keep raw chunk content in PostgreSQL. Use explicitly supplied embeddings and pin one model revision and vector dimension per workspace collection; refuse incompatible configuration on populated collections and document the rebuild procedure.
- Recheck the workspace marker, target scope, generation and attempt token under the workspace row lock before each external mutation and before publication. Hold the lock through each bounded object or vector mutation. Serialize deletion against those writes. Once all batches are acknowledged, publish the document configuration as indexed and update readiness/version in one DB transaction. The original and partial vectors may survive a failed attempt, but eligibility follows PostgreSQL. A retry reuses deterministic IDs and completes the same projection. A facts-only retry or repeated delivery must leave the version unchanged if eligible chunks are unchanged.
- Derive readiness from current SEC targets and PDF jobs that have been explicitly requested. In order, use `processing` when any relevant job is queued/processing, `ready` when all required targets and requested PDFs succeed, `partial` when requirements remain unmet and a relevant completed job has a usable indexed document or preferred fact, `failed` when a relevant terminal failure leaves no usable result, and `pending` when the current targets have no relevant jobs. Indexed documents with missing facts count as usable evidence. Expose target coverage in the job summary. A workspace requires coverage for at least one SEC company/year pair.
- Reuse the workspace lock in PATCH. Reject a change to the selected company/year pairs with 409 while a job is active. Renaming and scope-equivalent updates remain available. After a scope edit, recompute readiness and increment the corpus version if indexed eligibility changes. Retain out-of-scope SEC originals, chunks and vectors for reselection, exclude them from document/job reads and the eligible corpus, and delete them with the workspace. Persist scope checks independently of Chroma metadata.
- Extend workspace DELETE to remove the Chroma collection and all reserved or stored object keys before the final database cascade. Skip Chroma when the workspace has no durable record of a possible vector write. Persist that cleanup marker before the first collection mutation. A failure leaves the workspace hidden and deletion retryable. Treat already-absent keys/collections as successful cleanup. After an uncertain remote timeout or a hard worker crash, the runbook must cover quiescing writes, letting outstanding remote requests settle, and reconciling orphaned objects or collections using PostgreSQL records. Public financial facts survive workspace deletion.

### Configuration

Reuse `DatabaseSettings` and `StorageSettings`. Add M3-specific settings loaded only at ingestion entry points, including SEC contact, timeouts and limits, Redis broker/cache URLs, Chroma endpoint, and explicit embedding provider, model, dimension and credentials if applicable. Put Redis and Chroma behind an opt-in Compose profile, bind host ports to loopback and use named volumes and health checks. Use Redis logical separation for the local broker and public SEC cache, non-evicting Redis config, bounded cache size/TTL, and no Celery result backend. Verify ARM64 support and pin compatible Python packages and Chroma client/server versions. Choose parsers after a fixture comparison covering HTML hierarchy/tables and PDF page text, reviewing licenses. Verify one real embedding adapter on representative chunks, documenting model configuration, licensing, and any service cost before enabling it. A deterministic injected adapter supports local fixtures. Hosted embedding is opt-in and sending private PDFs to it requires a separate, explicit setting disabled by default.

## 6. File-Level Changes

| File Path | Action | Description |
|---|---|---|
| `backend/alembic/versions/0004_data_ingestion_financial_facts.py` | CREATE | Add M3 tables, constraints, indexes and document fields. |
| `backend/app/db/models.py` | MODIFY | Map ingestion jobs, financial facts, chunks and filing metadata. |
| `backend/app/api/ingestion.py`, `backend/app/schemas/ingestion.py` | CREATE | Define typed start and status contracts. |
| `backend/app/main.py` | MODIFY | Register ingestion router and sanitized error mapping. |
| `backend/app/api/documents.py`, `backend/app/schemas/documents.py` | MODIFY | Extend listing schema and preserve upload response. |
| `backend/app/services/{documents,workspaces,storage}.py` | MODIFY | Extend visibility, readiness, locked lifecycle, and bounded object reads. |
| `backend/app/services/{sec,financial_facts,ingestion}.py` | CREATE | Implement typed SEC inputs, normalization and durable orchestration. |
| `backend/app/ai/{parsing,chunking,embeddings,indexing}.py` | CREATE | Extract and chunk content and write embeddings through Chroma HTTP. |
| `backend/app/workers/{celery_app,tasks,reconcile}.py` | CREATE | Run ingestion and reconcile queued or stale jobs. |
| `backend/app/core/config.py`, `.env.example` | MODIFY | Add opt-in typed ingestion settings and examples. |
| `backend/pyproject.toml`, `backend/uv.lock` | MODIFY | Pin runtime dependencies and register ingestion test marker. |
| `docker-compose.yml`, `infra/minio/bootstrap.sh` | MODIFY | Add local ingestion services and scoped read permission. |
| `backend/tests/fixtures/m3/`, `backend/tests/test_{sec,financial_facts,ingestion_parsing,ingestion_api,ingestion_services}.py` | CREATE | Add source-backed fixtures and focused tests. |
| `backend/tests/{conftest,test_workspace_documents,test_storage_minio}.py` | MODIFY | Extend fixture coverage for migrations and object reads where needed. |
| `docs/adr/0002-ingestion-lifecycle.md` | CREATE | Record eligibility, retry boundaries, external cleanup, provider privacy, and the scope edit policy. |
| `README.md`, `backend/README.md`, `AGENTS.md` | MODIFY | Document completed behavior, verification, recovery, and agreed lifecycle decisions as implemented. |

## 7. Implementation Plan

- [x] Capture minimal source-backed fixtures for all six filings and their facts, with source URLs and expected values. Add comparative, amended, conflicting, malformed and missing-data cases. Test period and concept normalization against them.
- [x] Implement the typed SEC adapter, fetch rules, rate limiting and cache. Test fixture transport before live requests.
- [x] Add the M3 migration and models, and verify upgrade from M2 with existing workspaces and PDFs. Add bounded object reads and update local bucket policy.
- [x] Implement durable job creation, owner-scoped polling, worker claims, transitions, reconciliation and readiness. Exercise them with injected publisher and worker dependencies.
- [x] Implement document storage/resumption, bounded HTML/PDF extraction and canonical chunks. Implement the embedding adapter and Chroma projection, and verify known documents and stable IDs.
- [x] Integrate scope edits, document listing, index eligibility and deletion across workers and API. Exercise orderings with injected faults, then run the real-service suite with external providers replaced by fixtures.
- [x] Verify the selected real embedding adapter and the six-filing exit gate, document the opt-in SEC run and recovery procedures, and run regression suites and lint.

## 8. Edge Cases and Failure Handling

| Case | Expected outcome |
|---|---|
| Comparative `fy` disagrees with period, Apple 53-week year, wrong units, wrong form or accession | Use exact period boundaries and validated filing identity. Ignore incompatible candidates and expose coverage gaps. |
| Same filing repeats or a newer suitable amended/comparative fact arrives | Keep original accession and fact history, deduplicate exact repeats, and select the preferred valid observation deterministically. |
| SEC blocks access, returns malformed or oversized content, or responds 429/5xx | Enforce request budget, apply bounded retry where eligible and expose a safe code. Preserve previously committed data. |
| Broker dies before/after accepting publish, or the worker dies after claim | Keep the committed job pollable. Reconcile from DB, suppress duplicates, recover stale attempts, and terminate on exhausted budget. |
| Upload reservation, object read/hash, SQL commit, or Chroma write fails | Use observable job state, keep reservations recoverable, keep partial vector state ineligible, and retry deterministically when eligible. |
| Empty, encrypted, malformed or oversized PDF, or mismatched embedding batch | Fail with a stable error and no published vectors for that run. Preserve the source file for diagnosis. |
| Owner changes scope, deletes during a task, or retries after partial cleanup | Apply 409 to active scope changes, keep a marked workspace hidden, fence stale writes and permit idempotent cleanup retry. |
| Chroma schema/model changes or the service loses its volume | Use canonical data to rebuild under a compatible configuration before declaring the projection eligible. Document a quiesced local repair procedure and test deterministic rebuild. |

## 9. Testing Strategy

- **Unit and fixture tests** — Use mocked SEC transport, a fake clock and deterministic embeddings. Cover both issuer calendars, exact Decimal values, all five metrics, tie-breaks, duplicates, amendments, ambiguous observations, HTTP limits/backoff/caching, URL validation, parsers and locators, chunk determinism, finite embedding validation, and private PDF opt-in.
- **PostgreSQL tests** — Exercise clean upgrade and downgrade, upgrade from M2 data, uniqueness and scope constraints, owner versus foreign use, pagination and prior PDF response behavior, job transitions and retries, commit-before-publish, broker failure, stale attempts and generations, readiness/version and concurrent scope/delete. Cover writes interrupted before and after original PUT, vector upserts, and final commit.
- **Real local service tests** — Add an opt-in `ingestion` marker combined with `postgres`. Use real PostgreSQL, Redis, Celery, MinIO and Chroma. Use a disposable database, private test bucket, clean broker namespaces and isolated test Chroma workspace collections. Launch a real worker with fixture SEC transport and injected deterministic embeddings. Assert six stored/indexed filings and 30 preferred facts with source-backed values and provenance, plus one indexed text PDF. Compare canonical IDs, hashes, eligible vector counts and version on rerun. Exercise duplicate delivery, worker loss after claim, a failed partial index, broker restart and workspace deletion including out-of-scope artifacts.
- **Manual verification** — Start the local stack, apply migrations, run the worker, start ingestion as a workspace owner, poll job IDs and verify a second user sees 404. Check source locations and independent statement values against two original filings. Verify the configured real embedding adapter's dimensionality and successful Chroma upsert. An explicitly enabled live smoke run verifies SEC access if available. Record fixture and live results separately and document any access constraint.

For local worker operation, document `uv --directory backend run --locked celery -A app.workers.celery_app worker --concurrency=1` in a dedicated terminal and `uv --directory backend run --locked python -m app.workers.reconcile` for recovery.

Run from the repository root. Configure the disposable integration targets as in `backend/README.md`, extending that setup with Redis and Chroma test settings. The `ingestion` marker and worker/reconciliation commands are M3 deliverables.

```sh
docker compose --profile ingestion config --quiet
docker compose up -d --wait postgres minio redis chroma
uv --directory backend sync --locked
uv --directory backend run --locked alembic upgrade head
uv --directory backend run --locked alembic check
uv --directory backend run --locked pytest
uv --directory backend run --locked pytest -m 'postgres and not minio and not ingestion'
uv --directory backend run --locked pytest -m 'postgres and minio and not ingestion'
uv --directory backend run --locked pytest -m 'postgres and ingestion'
uv --directory backend run --locked ruff check .
uv --directory backend run --locked ruff format --check .
sh -n infra/minio/bootstrap.sh
git diff --check
```

## 10. Acceptance Criteria

- [x] **AC-01** (FR-01, NFR-01) The six expected original 10-K fixtures land in private object storage byte-for-byte, with matching size and SHA-256 and verified archive provenance. Tests exercise invalid paths, capped downloads, cache reuse and cross-host request limits.
- [x] **AC-02** (FR-02) All 30 preferred fixture pairs of metric and company/year match expected exact USD values and source accessions. Comparative periods, amendments, conflicting candidates and missing coverage are covered without synthetic values filling gaps.
- [x] **AC-03** (FR-03, NFR-01, NFR-02) The owner receives a durable job ID per target and can poll it. A second user gets 404. Concurrent starts, duplicate dispatches and committed jobs with failed publication preserve one logical job per target and dispatch successfully on recovery.
- [x] **AC-04** (FR-04, FR-05, NFR-01, NFR-02) All six filings and a text PDF produce bounded canonical chunks with section/page provenance and one corresponding eligible vector per chunk over Chroma HTTP. Duplicate delivery and repeated ingest keep stable IDs, hashes, vector counts and the corpus version. A failed batch publishes no incomplete index.
- [x] **AC-05** (FR-05, FR-06, NFR-02) Injected worker loss and broker/store failures recover or terminate with observable status and bounded attempts. Ready, partial and failed outcomes match DB coverage. Scope edits update eligibility, and deletion is retryable and removes workspace originals and its collection once recovered.
- [x] **AC-06** (NFR-01, NFR-03) Fresh and M2-upgrade migrations, rollback checks, existing health/auth/PDF regressions, the fixture-driven real-service suite, lockfile and Ruff checks pass. Default Compose starts PostgreSQL only. Docs cover ARM64 setup, provider opt-in, secret handling, explicit real embedding verification and recovery commands.

## 11. Constraints

- Follow the existing modular monolith, async API, ownership model, UUIDs, PostgreSQL/Alembic, and private object storage architecture. Eliminate network or parser blocking from the API event loop.
- Keep resources suitable for the 8 GB M2 MacBook Air. Broker, Chroma and MinIO are opt-in. Use bounded work units and low worker concurrency.
- Use fixture SEC and embedding inputs for routine tests. Record any live verification independently. Keep secrets and private document text out of source, task payloads, logs, and caches.
- Treat source text as data. Workers read only authorized sources and normalize numeric facts from structured SEC observations.

## 12. Assumptions and Risks

- This specification proposes one durable job per target, default SEC ingestion with explicit PDF selection, and a temporary 409 for scope edits during active jobs. Deselected filings remain reusable and hidden until reselected or the workspace is deleted.
- The fixed fiscal calendar and initial concept candidates must be checked against source-backed fixtures. Company Facts content can change as later filings appear. Pin fixture inputs and identify the selected source accessions in verification evidence.
- The parser libraries, real embedding model/provider, and exact package and image versions are implementation decisions. Verify native ARM64 compatibility, licensing and resource use. Live SEC access requires an operator contact, and hosted embeddings require explicit configuration.
- PostgreSQL cannot commit atomically with MinIO and Chroma. Deterministic IDs, durable reservations, lock-guarded mutations, bounded retries, and a documented reconciliation procedure address uncertain remote outcomes.

## 13. Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-12-02
- Requirements Passed: 9/9
- Acceptance Criteria Passed: 6/6
- Tests Passed: 75/75 in the repository suite
- Blocking Issues: 0

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | The full-stack fixture test matched all six MinIO objects byte-for-byte with fixture hashes and SEC archive URLs. SEC unit tests covered invalid paths, download caps, cache reuse, and limiter use for both hosts. Live EDGAR independently returned all six expected original accessions and HTML files. |
| AC-02 | PASS | The fixture and real PostgreSQL suites checked all 30 exact USD values and preferred source accessions. Unit tests covered annual period bounds, comparative years, amendments, conflicts, and missing metrics. Live EDGAR Company Facts normalized to 30 preferred values matching the original statement values in the manifest. |
| AC-03 | PASS | PostgreSQL API and full-stack tests checked authenticated admission, foreign job polling returning 404, concurrent identical starts, duplicate delivery, and recovery after publication failure. A separate Redis stop/start probe reconciled the same job ID to success with one worker claim. |
| AC-04 | PASS | Six filing fixtures and one PDF indexed through HTTP Chroma. Repeat runs and parser upgrades preserved the expected IDs and version behavior, and failed batches stayed ineligible. The revised parser preserves heading order and available anchors across semantic wrappers, inline anchors and mixed text. All six original SEC filings parsed and chunked after the fix. |
| AC-05 | PASS | The PostgreSQL and full-stack tests covered expired attempts, a killed Celery child, broker refusal, an acknowledged S3 PUT whose completion was reported as failed, partial vector writes, scope edits, and cleanup retry. Pausing deletion during an active index write and recovering the deletion left the workspace collection absent. |
| AC-06 | PASS | Locked install, migrations, schema check, regression tests and Ruff passed. Default Compose selection was PostgreSQL only. The updated setup guide documents the finite ingestion limits, and running its image architecture procedure returned `arm64` for all four services. |

All six functional requirements and three non-functional requirements passed. The original M3-V01 and M3-V02 cases passed, and the follow-up closed the section provenance gap in M3-V03.

### Validation Results

| Check | Command or procedure | Result |
|---|---|---|
| Compose and platform | `docker compose --env-file <isolated-env> --profile ingestion config --quiet`, default `config --services`, `up -d --wait postgres minio redis chroma`, and `docker image inspect` | PASS. Only PostgreSQL was enabled by default. The four test services ran on ARM64 with loopback bindings. |
| Dependencies and migrations | `uv --directory backend sync --locked`, `uv --directory backend run --locked alembic upgrade head`, and `uv --directory backend run --locked alembic check` | PASS. Alembic detected no schema drift. The Pytest database fixture exercised a clean round trip. The M2 migration regression verified that an existing PDF survived downgrade and re-upgrade. |
| Complete repository suite | `uv --directory backend run --locked pytest -m ''` with disposable PostgreSQL, MinIO, Redis, and Chroma | PASS. 75 passed after the parser fix. One Starlette TestClient deprecation warning. |
| Redis restart | Stopped isolated Redis, submitted an authenticated fixture job, restarted Redis, ran the reconciler, and polled with owner and foreign credentials | PASS. The queued job survived, the worker processed the same ID once, and the second user received 404. |
| Live EDGAR | The independent audit checked current Submissions, Company Facts, and archive responses. This follow-up fetched and parsed all six original filings with `lxml-html-3` and spot-checked two source rows. | PASS. The independent audit matched six accessions and 30 metric values. All six originals parsed and chunked with the new version and both spot-checked rows had anchors present in their originals. |
| Live Gemini and Chroma | Sent two synthetic snippets through the configured Gemini Embedding 2 adapter, validated values, and stored and counted them in a temporary Chroma collection | PASS in the independent rerun. Chroma accepted both finite 768-dimensional vectors. |
| HTML boundary cases | From `backend/`, ran `.venv/bin/python -m pytest tests/test_ingestion_parsing.py` | PASS. 17 passed. Cases covered semantic wrappers, inline and standalone anchors, anchor precedence, mixed-text ordering, chunk locators, and the earlier heading, table and PDF regressions. |
| Lint, format, shell and secrets | `backend/.venv/bin/ruff check backend`, `backend/.venv/bin/ruff format --check backend`, `sh -n infra/minio/bootstrap.sh`, `git diff --check`, and `git check-ignore .env` | PASS. The secret fields in the checked-in environment template were blank. |

The FY2024 source spot checks used Apple's consolidated net sales and Microsoft's consolidated total liabilities. [Apple FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm), [Microsoft FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/789019/000095017024087843/msft-20240630.htm).

### Issues Found

All three findings from the audits are resolved.

| ID | Severity | Finding or resolution | Blocking |
|---|---|---|---|
| M3-V01 | MEDIUM | [HTML extraction](../backend/app/ai/parsing.py) preserves lower-level heading order, anchors, and data rows with scoped row labels. Regressions cover semantic and plain-cell column headers across chunk boundaries. The reset test simulated an existing `lxml-html-1` projection, then rebuilt it with `lxml-html-2` while reusing its PDF chunks. | NO |
| M3-V02 | LOW | The [backend setup guide](../backend/README.md#start-m3-ingestion) includes the tested ARM64 image procedure and the implemented SEC, PDF, extraction, chunk, embedding and job bounds. | NO |
| M3-V03 | MEDIUM | [HTML traversal and anchor collection](../backend/app/ai/parsing.py) now retain ordered sections inside semantic wrappers and collect valid leading inline anchors before flattening heading text. Regressions cover mixed text, stale-anchor prevention, and locators on published chunk inputs. The full-stack reset test replaced SEC chunk IDs and reused resubmitted PDF chunk IDs. | NO |

### Verification Limitations

The six-filing end-to-end ingestion test used compact SEC fixtures and deterministic embeddings. The live checks independently verified all six original filings and Company Facts, plus the hosted embedding-to-Chroma path with synthetic text. They did not submit a full six-filing corpus or user PDFs to Gemini. The verification used disposable local services.

### Final Verdict

M3 is complete. All six acceptance criteria passed. The full-stack rebuild test verified the upgrade from `lxml-html-2` to `lxml-html-3` on a disposable workspace. Existing workspaces can adopt the new HTML projection through the documented reset and re-ingestion procedure.
