# M6 — Production Engineering

## Metadata

- Task: `m6_production_engineering`
- Status: COMPLETED
- Created: 2026-12-05
- Dependencies: M1–M5, Alembic revision `0005_research_reports`, existing PostgreSQL and Redis services, and Chroma for document retrieval. Gemini and Langfuse credentials are optional and require operator opt-in.

## 1. Objective

Run comparative research in Celery and let clients observe progress and recover verified results after a disconnect. Keep direct queries responsive, protect expensive entry points, and demonstrate with repeatable tests that dependency failures preserve durable state and that caching reduces work without serving stale or unauthorized evidence.

## 2. Current State

| Area | Existing implementation |
|---|---|
| Research API | `app/api/research.py` has synchronous `create_report` (`201`) and `run_request`, which cancels work on disconnect. `get_run` and `get_report` call `read_saved`. `app/api/retrieval.py` dispatches `/query` between M4 document Q&A and M5 research using `QueryRequest.workflow`. |
| Research and persistence | `app/ai/research_graph.py` already has typed planning, bounded parallel work and one targeted follow-up. `execute_research` in `app/services/research.py` verifies evidence under the workspace lock for reports. `insert_report` in `app/services/reports.py` creates a completed run, report and citations in one transaction. `read_saved` applies owner, selected-pair and chunk-publication checks. `ResearchRun` currently only allows `completed`. |
| Worker reliability | `app/workers/celery_app.py` has a JSON-only ingestion queue with late acknowledgements and a 900-second Redis visibility timeout. `ingestion_jobs.py`, `publishing.py`, and `reconcile.py` implement generation-checked claims, leases, commit-before-publish and bounded manual repair. `app/db/session.py::standalone_sessions` scopes async database resources to a worker invocation. |
| Versions and caching | `SECClient` has a bounded Redis cache. `RankingRuntime` has a bounded in-process BM25 corpus keyed by workspace and index version. `rank_passages` filters canonical rows before ranking and accepts an injected query vector. `get_financial_metrics` reads global financial observations through an owned workspace and chooses a preferred observation. `persist_facts` deduplicates observations and currently has no cache revision. |
| Security and operations | `Owner` validates bearer auth and user existence. `main.py` maps several domain errors to sanitized `detail` responses. `GeminiResearchModel` records usage on supported responses. The repository has no research SSE, distributed admission controls, or Langfuse integration. Compose already provides localhost-bound, non-evicting Redis under the ingestion profile. |

M5 verification and existing live smoke limitations are recorded in [the M5 spec](m5_agentic_research_engine.md). Current citation retention rules are in [ADR 0003](../docs/adr/0003-research-execution-and-provenance.md).

## 3. Scope

### In Scope

- Durable comparative research admission, delivery, claims, recovery, and report completion.
- Authorized SSE for background progress and opt-in SSE for existing document Q&A, ending with a verified response.
- Cache-aside for financial lookups, query embeddings and ranked document IDs, with versioned invalidation and Redis fallback.
- Rate limiting for login and expensive research/retrieval entry points, consistent safe errors, structured logs, and optional Langfuse tracing.
- Failure-injection verification, measured performance, and local operating documentation.

### Out of Scope

- M7 frontend, cloud deployment, proxy configuration changes, and broader portfolio evaluation.
- Token-by-token model output, Redis Streams replay, user cancellation of background runs, conversation persistence, and a transactional outbox.
- New research tools, model changes, new search infrastructure, and expanded private-document processing permissions.

## 4. Requirements

### Functional Requirements

- FR-01 — Accept valid comparative research requests with `202`, a durable `run_id`, and a status URL. Support optional request idempotency. Recover a committed run after a lost broker publication or response.
- FR-02 — Execute the existing report graph in a dedicated queue. Fence duplicate and stale deliveries. Commit verified report content, citations and completion atomically. Bound retries and recover abandoned queued/running work.
- FR-03 — Expose queued, running, completed and failed status through owned reads. Stream progress and terminal status using bearer-authenticated SSE. Reconnect from current durable state and recover the completed report.
- FR-04 — Stream M4 document Q&A when the client requests SSE. Return the existing validated `AnswerResponse` as the result event. Disconnect cancels interactive work. Existing JSON Q&A and synchronous financial research clients retain their behavior.
- FR-05 — Implement TTL-bound, authorized caches for fact results, query embeddings and ranked IDs. Make committed facts and corpus changes visible to subsequent requests. Preserve report revalidation and private-document rules.
- FR-06 — Enforce atomic distributed limits for login, document search/Q&A and research submission. Return `429` with `Retry-After` when a limit is exceeded and a sanitized `503` when an enabled limiter is unavailable.
- FR-07 — Record structured correlation, phase durations, sanitized outcomes and available model usage. Support metadata-only Langfuse export with explicit opt-in.
- FR-08 — Add executable verification and record cold/warm latency, cache hit rates, provider or database work avoided, queue/run latency, measured concurrency and job success rate.

### Non-Functional Requirements

- NFR-01 — Use PostgreSQL as authority for ownership, current corpus and preferred facts, run state and reports. Cold, expired, corrupt or unavailable cache entries must fall back to canonical behavior. A progress-channel outage must leave polling, report reads and committed work available.
- NFR-02 — Protect every API and stream read against cross-workspace access. Keep secrets, email addresses, query text, raw provider payloads and document contents out of operational logs and trace exports. SSE sends only allowlisted progress fields or authorized validated output.
- NFR-03 — Bound API bodies, delivery attempts, execution/lease durations, broker and Redis waits, subscriber lifetime and concurrency. Keep blocking broker operations off the API event loop and close clients, sessions and subscriber resources.
- NFR-04 — Migrate existing M5 runs and reports in place. Preserve completed response fields, report IDs, citation semantics and the M1–M5 paths outside the specified contract changes.
- NFR-05 — The normal test path uses deterministic provider doubles. The full verification path exercises real PostgreSQL, Redis, a prefork worker and an actual ASGI stream, using only disposable test services.

## 5. Technical Design

### API contracts

All paths below are under `/api/v1`. Keep existing 16 KiB research/retrieval body limits and `SearchRequest` validation. Reject NUL in the question at admission. If `local_plan` can conclusively identify a wrong route or clarification, return the existing sanitized `422` code before enqueueing. Hosted classification runs in the worker, so a request requiring it can receive `202` and then fail with an equivalent safe code.

| Method and path | Success contract |
|---|---|
| `POST /workspaces/{workspace_id}/research` | `202` with a `Location` pointing at `/api/v1/research/{run_id}` and a queued acknowledgement containing `run_id`, `workspace_id`, `status`, and `created_at`. An idempotent replay returns the original admission acknowledgement and URL. |
| `GET /research/{run_id}` | `200` with a status-discriminated response. Every state has `run_id`, `workspace_id`, `status`, `created_at`. Queued and running expose attempt count. Failed exposes `finished_at` and `error.code`. Completed retains the M5 `ResearchRunResponse` with `outcome`, `report_id`, and `completed_at`. |
| `GET /research/{run_id}/events` | `200` SSE with an initial status snapshot. Running subscribers get live stage notifications where available and a durable terminal status. A terminal run sends its terminal snapshot and closes. |
| `GET /reports/{report_id}` | Existing M5 `200` response with verified tables, charts, excerpts and citations. |
| `POST /workspaces/{workspace_id}/query` | Existing JSON response by default. A positive, explicit `Accept: text/event-stream` opts the existing default Q&A path (`workflow` omitted or null) into SSE. Wildcards retain JSON. A stream request for `workflow=research` returns `406` with a safe error. |

Use `Cache-Control: no-store` for run, report and query responses. Add `Vary: Accept` to `/query`. Keep standard `401` bearer challenges and consistent resource `404` behavior. For new errors use `detail.code` with documented stable values. Use `409` for a conflicting idempotency key, `429` for quota exhaustion and `503` for dependency outages before headers. A valid, committed run receives `202` during a recoverable publication failure. A database failure before commit or explicitly disabled background admission returns `503`.

`Idempotency-Key` is optional, 1–128 ASCII characters from `[A-Za-z0-9._-]`. Store its digest under a unique workspace-scoped index and store a digest of the complete validated request with defaults. Canonicalize set-like company/year filters and preserve the exact parsed query. Resolve concurrent admissions under the workspace lock. An identical retry with quota available returns the original acknowledgement. A different valid request using the same key returns `409`. Requests without a key create independent runs. Keys live with their run.

### Migration and state ownership

Extend `research_runs` through an Alembic revision based on `0005_research_reports`. Keep `query` as the canonical question and store the remaining validated request fields in a versioned JSONB envelope. Keep admission company/year pairs separately from the existing `authorized_pairs`, which record the result's actual required scope. Use typed columns for `attempts`, `generation`, `next_attempt_at`, `published_at`, `lease_until`, `started_at`, `finished_at`, `error_code`, request/idempotency digests, and admission request ID. Make `outcome` and `completed_at` nullable outside completion. Add checks for state, outcome, timestamps, nonnegative counters and lease ownership, plus indexes supporting due-queue and expired-lease scans. Backfill existing runs as completed with `finished_at = completed_at`, retaining their original data and zero worker attempts. Preserve workspace deletion cascades and the unique report-per-run constraint. Downgrade restores the M5 schema after removing M6 queued, running and failed rows. Document this data loss and require workers/admission to be stopped before a downgrade.

| Transition | Durable behavior |
|---|---|
| Admit → `queued` | Under the active workspace lock, write request envelope, selected pairs, generation 1 and due time. Commit before a bounded best-effort dispatch. Mark publication conditionally on the matching queued generation. |
| `queued` → `running` | Lock active workspace before run, recheck generation, due time, deadline and state, and claim once. Increment the attempt count and set the lease. Recheck the admitted scope and capture the current document projection for this attempt. |
| `running` → `completed` | Reacquire locks in workspace-then-run order and confirm generation, live lease and scope. Reuse `verify_result`, perform a fresh uncached preferred-fact read, build the report with the existing deterministic builders, then save it against the claimed run ID and update status in one transaction. No external network calls under these locks. |
| `running` → `queued` or `failed` | Apply a generation-checked transition. Retry eligible transient failures with a new generation and a due timestamp. Otherwise save a safe terminal code. Clear the lease on either transition. |
| Reconcile | Batch overdue queued rows and expired running leases. Recheck eligibility under lock. Republish stale queued rows at the same generation, advance the generation when reclaiming an expired attempt, and mark exhausted or overdue work failed. Publish only after committing the transition. |

The workspace owner comes from trusted persisted workspace state. Compare current selected pairs with the admitted set before graph work. A changed selection fails the run with `scope_changed`. Document projection changes before claim use the current projection. Changes during an attempt use the M5 guards and may retry against a fresh projection if the selected pairs still match. Completed readers continue to use `read_saved` visibility rules. For queued, running and failed runs, require an active, owned workspace. Read failures reveal neither request content nor provider details. A deleting/deleted workspace yields `404` and cannot receive a report from a stale worker.

### Delivery, retries and recovery

- Register the report task in the existing Celery app and route it explicitly to `finresearch_research`. Ingestion consumers select `finresearch_ingestion` explicitly. Publish `[run_id, generation]` only. Keep JSON-only messages, late acknowledgement, worker-lost redelivery and no Celery result backend. Use an independent prefork worker at concurrency 1 for the local demo.
- Reuse existing worker session lifecycle and extract shared model/resource construction from API startup as needed. Instantiate clients, graph semaphores and sessions inside the worker process and its event loop. Keep hosted flags, M5 per-call budgets and corpus checks. Treat existing verified partial outcomes as completions with their gaps.
- Initial defaults are a 90-second async attempt deadline, 120-second hard task limit, 150-second lease, three claims per run, and a 15-minute deadline from admission for claiming or completing. A lease is capped by the run deadline. Keep the broker visibility timeout above the task hard limit. Run reconciliation every 30 seconds and treat a queued publication older than 90 seconds as eligible for republishing. Retry using database due times with 5- and 15-second delays plus bounded jitter. Worker and reconciler check deadlines against the database clock. No retry requires an already scheduled broker message.
- Treat model validation and route mismatch as terminal. Retry timeouts, confirmed transient dependency failures, projection races and abandoned leases within the limits. Split ambiguous adapter errors into typed transient and permanent failures where needed. Stable failure codes include `invalid_query`, `use_query`, existing clarification codes, `scope_changed`, `invalid_research_output`, `dependency_unavailable`, `attempts_exhausted` and `run_expired`. A transient database failure that prevents recording an attempt outcome leaves the lease recoverable. Publish stage hints only for the currently attempted generation, and never use them to decide persistence.
- Provide a supervised research reconciler with one-shot and continuous modes. It starts independently of the broker and tolerates individual scan/publish failures with sanitized logs and a capped delay. Use a bounded batch of 100, short transactions and lock rechecks so multiple instances are safe. A broker publish can succeed while its acknowledgement is lost. Tests must demonstrate safe duplicate delivery and acknowledge the possibility of repeated external calls around crashes.

### SSE protocol

- Use `text/event-stream`, no-store, and `X-Accel-Buffering: no`. Serialize each event as typed JSON with a single `data:` line. Use heartbeat comments every 15 seconds when idle. Document bearer `fetch` or `curl -N` usage. Do not add query-token support. Reuse the validated JWT claims to close the stream at token expiry.
- For research, emit `status` for queued/running snapshots, `progress` for known stages (`planning`, `retrieving`, `verifying`, `saving`) and `completed` or `failed` with the corresponding GET status payload. Use best-effort Redis Pub/Sub scoped to the run, carrying only stage and generation. While connected, recheck durable authorization and status every three seconds and before emitting an optional Redis hint. Discard hints from other generations or non-running state. Polling detects terminal state even when a publish is missed or Redis is unavailable. `Last-Event-ID` has no replay semantics. Reconnection starts from a current database snapshot.
- Authenticate and authorize before stream headers. Use fresh short-lived sessions for stream checks, and release the auth transaction before yielding. If visibility is lost, close the stream without disclosing new content. If status cannot be safely checked, send a generic `error` event where possible and close. Cap any research stream at five minutes and at JWT expiry. Bound live streams per process with a configurable default of 20 and release capacity on disconnect, expiry, error and normal close.
- For M4 Q&A, use the same `answer_question` pipeline with a bounded progress callback at retrieval/generation/verification boundaries. Emit `progress`, then exactly one `result` with `AnswerResponse` after verification and a final access check, or one safe `error`. Keep the 35-second execution budget even after streaming headers and apply the bearer expiry and capacity cap to this stream as well. Use a fresh task-scoped session and cancel and await work on disconnect. JSON Q&A keeps normal HTTP errors. The report stream owns only its subscriber, so disconnect cannot cancel worker execution.

### Cache policy

Use the existing Redis Python dependency and a bounded async client. Stream notifications, cache entries and limiter keys have separate prefixes. Redis cache operations have a short timeout (initially 150 ms). Use typed JSON payloads, cache schema versions, TTLs, maximum value sizes and validation on read. Treat Redis errors or malformed values as misses, and record low-cardinality outcomes. Keep the existing SEC cache and process-local sparse rank cache.

| Cache | TTL and key ingredients | Correctness rules |
|---|---|---|
| Financial results | 1 hour. Owner/workspace, selected-pair fingerprint, sorted authorized fact keys, financial read/schema version and committed global fact revision. | Authorize the workspace and current pairs before reading Redis. Increment a PostgreSQL singleton revision in the same transaction as newly inserted observations in `persist_facts`, using actual insert results to skip conflicts. Supported repair/import scripts must use that write path or bump the revision atomically. Use a revision fence before and after filling or accepting a cache hit. A changed revision retries with current data or bypasses caching. Do not use this cache in final M5 evidence verification. |
| Query vectors | 24 hours. Owner/workspace, full corpus projection, query embedding identity/task/dimensions and a digest of the exact validated embedding input. | Authorize and establish current eligible candidates first, preserve private-data settings, and run the existing research guard before using a vector. Validate dimensions and finite nonzero values. Injected evaluation vectors bypass both Redis caches in the retrieval pipeline. |
| Ranked chunk IDs | 30 minutes. Owner/workspace, projection version/config/collection, exact validated query digest, canonical filters, mode/top-k, embedding and ranking/reranker versions, and effective eligible-ID fingerprint after policy and custom filters. | Cache a bounded ordered ID list. Resolve against the current canonical candidate map and reject unknown or repeated IDs. Preserve projection checks and generation/evidence guards. Do not store passages, answers, or raw query text. |

Cache reusable lookup and ranking stages. Use current authorization and existing projection guards on every path, including hits. Ingestion publication, index reset, and scope edits that change the eligible document set must invalidate the old document projection. Workspace deletion must block cache access immediately. A scope edit that preserves the eligible document set still changes the selected-pair key for financial lookups. Audit and test each path. Keep the financial revision independent of corpus version, since a fact can become visible before the associated filing is published. Recheck scope after a cache hit before returning a financial result to its caller. The small global revision is deliberately conservative for the fixed MVP corpus.

### Rate limiting and observability

- Implement an atomic Redis fixed window per bucket with expiry and integer `Retry-After` derived from the bucket's remaining TTL. Suggested defaults are 30 login attempts per IP per 60 seconds and 5 per normalized-email HMAC per 60 seconds, 30 search/document Q&A requests per owner per 60 seconds (shared across JSON and SSE), 10 synchronous research queries per owner per 60 seconds, and 5 report submissions per owner per 60 seconds. Validate settings and count failed credential attempts before Argon2 work. Apply research limits after ownership checks and before expensive work. Forwarded headers only influence the client IP through an explicitly trusted server/proxy configuration. Document fixed-window bursts and use generic responses for login limits.
- Allow an explicit development/test opt-out for limits so the existing PostgreSQL-only setup remains usable. Require limits for production mode and fail closed on the protected routes if limiter storage is unavailable. Keep GET status and report reads free of these admission buckets. Document that clearing rate-limit keys resets counters. Keep production broker/control Redis separate from evictable cache storage. Local development may use separate logical Redis databases on the existing non-evicting instance.
- Add server-generated request IDs, return `X-Request-ID`, and carry the admission ID into work via the durable row. Structure log fields around `request_id`, `workspace_id`, `run_id`, existing ingestion `job_id` where relevant, phase, attempt, cache status, duration and safe error code. Record provider stage, allowed model name, input/output/embedding usage where actually returned, and queue/attempt/total durations. Missing usage remains unmeasured. Avoid logging exception bodies or validation input.
- Default to local structured telemetry. Provide a lazily loaded optional Langfuse extra with an explicitly configured endpoint and credentials. Pin a compatible SDK during implementation and use manual observations for run, model and tool phases with allowlisted fields. Apply export-stage masking and test the assembled payload. Avoid automatic prompt capture and instrument cleanup with bounded export/shutdown. Provider or exporter failure must preserve normal product error and recovery behavior. [Langfuse manual instrumentation](https://langfuse.com/docs/observability/sdk/instrumentation) · [Langfuse masking](https://langfuse.com/docs/observability/features/masking)

## 6. File-Level Changes

Paths are relative to repository root. All CREATE rows are proposed paths.

| File Path | Action | Description |
|---|---|---|
| `backend/app/db/models.py` | MODIFY | Lifecycle columns and constraints, indexes, financial revision row. |
| `backend/alembic/versions/0006_research_reliability.py` | CREATE | Add lifecycle schema, financial revision, and in-place M5 backfill. |
| `backend/app/schemas/research.py` | MODIFY | Accepted envelope, status union, safe errors and typed events. |
| `backend/app/api/research.py` | MODIFY | Durable submit, status reads and run event stream. |
| `backend/app/api/retrieval.py` | MODIFY | SSE opt-in, admission limits and retained JSON behavior. |
| `backend/app/api/auth.py`, `backend/app/core/security.py` | MODIFY | Login limits and validated token expiry for streaming. |
| `backend/app/services/research_runs.py` | CREATE | Admission, lock-ordered transitions, owner-scoped status and reconciliation queries. |
| `backend/app/services/research.py`, `backend/app/services/reports.py`, `backend/app/services/research_errors.py` | MODIFY | Reuse graph and verifier, write against an existing run, and map safe errors. |
| `backend/app/ai/research_graph.py`, `backend/app/services/document_qa.py` | MODIFY | Bounded optional progress hooks. |
| `backend/app/api/streaming.py` | CREATE | Event formatting, heartbeat, stream lifetime and disconnect cleanup shared by research and Q&A. |
| `backend/app/services/research_resources.py` | CREATE | Shared API and worker client construction within process and event-loop lifecycles. |
| `backend/app/workers/celery_app.py` | MODIFY | Register and route research tasks using a separate queue. |
| `backend/app/workers/research_tasks.py`, `backend/app/workers/research_publishing.py`, `backend/app/workers/research_reconcile.py` | CREATE | Research delivery, bounded publishing and periodic/one-shot recovery. |
| `backend/app/services/cache.py`, `backend/app/services/rate_limits.py` | CREATE | Redis cache-aside primitives and atomic request admission. |
| `backend/app/services/retrieval.py`, `backend/app/services/financial_lookup.py`, `backend/app/services/financial_facts.py` | MODIFY | Integrate scoped caches and transactionally advance fact revision. |
| `backend/app/core/config.py`, `backend/app/main.py`, `.env.example` | MODIFY | Validated feature settings, resources, lifespan, request correlation and safe exception mapping. |
| `backend/app/core/telemetry.py` | CREATE | Structured operational fields and explicitly enabled trace export. |
| `backend/pyproject.toml`, `backend/uv.lock` | MODIFY | Add M6 test marker and compatible locked optional Langfuse extra. |
| `backend/tests/conftest.py` | MODIFY | Disposable Redis and feature-specific fixtures, with existing database safeguards. |
| `backend/tests/test_research_api.py`, `backend/tests/test_research_migration.py` | MODIFY | Adapt M5 comparative API coverage to asynchronous admission and test upgrade of existing results. |
| `backend/tests/test_m6_research.py`, `backend/tests/test_m6_streaming.py`, `backend/tests/test_m6_redis.py` | CREATE | Real queue/recovery, live streaming, cache and admission regressions. |
| `backend/app/ai/m6_measurement.py`, `docs/m6_performance.md` | CREATE | Reproducible harness and measured results with methodology. |
| `backend/README.md`, `AGENTS.md` | MODIFY | Document migration, worker and reconciler startup, SSE, outage behavior and actual milestone status. |
| `docs/adr/0004-background-research-and-streaming.md` | CREATE | Record delivery fencing, live progress semantics and cache invalidation decisions. |

## 7. Implementation Plan

- [x] 1. Add migration, typed states, deadline/lease checks and lock-ordered transition tests, including seeded M5 data.
- [x] 2. Refactor existing report persistence to finish a claimed run in one transaction. Add worker task, queue routing, dispatch, reconciliation and failure-injection coverage.
- [x] 3. Switch comparative submission and status routes to the M6 contract. Verify ownership, idempotency, historical visibility and original run/report IDs.
- [x] 4. Add bearer SSE for report progress and opt-in document Q&A. Verify live disconnect, reconnect, token expiry, terminal ordering and resource cleanup.
- [x] 5. Add scoped Redis caches, the transactionally advanced fact revision, and rate limits. Exercise canonical fallbacks, concurrent invalidation and protected route outages.
- [x] 6. Wire safe logs and optional tracing. Verify exported data and test disabled and failing exporters.
- [x] 7. Run test suites, document the local operating procedure and migration implications, execute the measurement harness, and record actual results and limitations.

## 8. Edge Cases and Failure Handling

| Scenario | Expected behavior |
|---|---|
| Commit succeeds and broker publish fails or acknowledgement is lost | Client can poll its durable run. If the client misses the response, the same idempotency key resolves to the same run. The reconciler republishes a due row. |
| Worker dies during graph execution or after committing completion | Lease recovery or redelivery proceeds safely. An expired generation cannot finish the run. A completed delivery is a no-op. |
| Report or citation insert fails | Transaction rolls back the report, citations and completion together. Retry or recover under the same bounded lifecycle. |
| Client disconnects or Redis loses a progress notification | Close and clean up the subscriber. Work continues. The next GET or SSE connection sees current durable state. |
| Selection changes, chunk becomes ineligible, or workspace is deleted | Reuse active ownership and publication checks. Refuse stale writes. Completed snapshots keep M5 visibility rules. Cross-workspace status and events return the same resource `404`. |
| Provider timeout, permanent validation error, or partial evidence | Retry only typed transient failures within budgets. Invalid output fails safely. A verified partial report remains a completed run with explicit gaps. |
| Cache payload is malformed or revision changes during a lookup | Discard malformed entries. On a revision race, use canonical reads under the latest available revision. Final report verification reads PostgreSQL directly. |
| Redis cache or limiter is unavailable | Caches bypass and SSE falls back to GET-backed status checks. Affected rate-limited routes return `503` if limits are enforced. Existing runs and authorized reads remain independent of limiter availability. |
| SSE connection reaches capacity, loses auth, or stalls | Reject over-capacity requests before headers, end expired or unauthorized streams, and release resources on disconnect or server send timeout. Document heartbeat, stream cap and supported proxy behavior. |

## 9. Testing Strategy

**Unit and contract tests.** Cover transition eligibility, clocks and retries, status/event serialization, claim fencing, idempotency canonicalization, Redis key partitioning and payload validation, quota arithmetic, and telemetry allowlists. Use injected clocks and deterministic jitter. Assert unchanged JSON response schemas for direct financial research and M4 Q&A, including existing body limits and sanitized validation errors.

**Integration tests.** Upgrade fresh and M5-seeded databases, inspect checks and indexes, and downgrade/re-upgrade with historical results intact. Exercise Redis and real Celery prefork delivery with deterministic provider doubles, including broker unavailability followed by reconciler recovery, duplicate publication, worker kill after claim, stale finalization and a forced citation rollback. Compare status/report visibility for two users, after scope changes and after workspace deletion. Use a real HTTP stream to disconnect after a nonterminal event, reconnect, and verify one durable report and its citations. In the Q&A path, assert the disconnect cancels work and leaves no subscriber/session. Verify terminal recovery with Pub/Sub unavailable. Test request limits concurrently against real Redis and demonstrate hit, miss, outage, TTL, scope changes, successful publication and fact-amendment behavior. Include a concurrent lookup versus fact-revision change. Verify trace exports with an in-test collector and secret/private-content canaries.

**Commands.** From the repository root, use `docker compose up -d --wait postgres redis chroma` for the M6 integration services. Supply `TEST_DATABASE_URL` for a dedicated asyncpg database ending in `_test`, `TEST_CHROMA_URL` for disposable Chroma, and a proposed `TEST_M6_REDIS_URL` for isolated Redis. Use the existing ingestion and MinIO fixtures and variables when running those suites. From `backend/` run:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked pytest -m 'postgres and m6' --tb=short
uv run --locked pytest -m 'postgres and research' --tb=short
uv run --locked pytest -m 'postgres and retrieval' --tb=short
uv run --locked pytest -m 'postgres and not minio and not ingestion and not retrieval and not m6' --tb=short
uv run --locked pytest -m 'postgres and ingestion' --tb=short
uv run --locked ruff check .
uv run --locked ruff format --check .
```

Run `uv run --locked alembic upgrade head` and `uv run --locked alembic check` with `DATABASE_URL` explicitly pointed at the disposable database. Verify `uv sync --locked --extra observability` for the optional exporter path. There is no dedicated backend type-check/build command configured in `pyproject.toml`.

**Manual verification.** Start the API, a dedicated research worker (`uv --directory backend run --locked celery -A app.workers.celery_app worker -Q finresearch_research --concurrency=1`) and the proposed reconciler (`uv --directory backend run --locked python -m app.workers.research_reconcile --watch`). Submit a comparison and follow `Location`. Start `curl -N` with a bearer header, disconnect before completion, reconnect and fetch the saved report. Repeat with Redis progress disabled or unreachable while the broker remains available. Try opt-in document Q&A with the SSE Accept header and validate the final typed result. Use fixture-backed provider doubles for required checks. A live public SEC run is optional.

**Performance measurement.** Provide `uv run --locked python -m app.ai.m6_measurement` with documented arguments and fixture configuration. Use the same fixture questions and corpus versions across runs. Compare caches disabled/cold with repeated warm lookups, keeping connection warmup separate. Record at least 30 measured requests per cache condition, P50/P95 with the percentile method, hit rates by cache, comparable response/citation content, and underlying preferred-fact scans, embedding calls and ranking calls. Measure comparative runs at worker concurrency 1 with client submission concurrency 1 and 4, recording sample count, admission latency, queue wait, run duration and completion/failure rate. Report machine, versions, settings and whether providers are doubles. A cache benefit requires fewer underlying calls on warmed identical requests with equivalent output. Report measured latency even if it regresses. Label actual provider usage separately from estimates. Report cost only when measured usage and a dated price source are available.

## 10. Acceptance Criteria

- [x] AC-01 (FR-01, NFR-04) — A valid POST returns `202` and a durable status URL before report execution completes. Replaying an identical keyed request yields one run ID. A conflicting payload returns `409`. Historical M5 completed runs retain their IDs, body shape and citations after migration.
- [x] AC-02 (FR-02, NFR-01, NFR-03, NFR-05) — Real Celery/PostgreSQL/Redis tests prove recovery after broker publish failure and worker death. Duplicate delivery, an expired claim and an injected citation error produce zero partial reports and at most one completed report per run. An unrecoverable run reaches `failed` with a safe code within the configured recovery bounds during healthy reconciliation.
- [x] AC-03 (FR-03, NFR-01, NFR-02, NFR-03) — A live bearer SSE client gets an initial status, disconnects while a fixture run is active, reconnects, and fetches a completed report with verified citations. Dropped progress and Pub/Sub outage still yield a terminal snapshot. Foreign owners, invalid/expired tokens and deleted resources disclose no progress or report content.
- [x] AC-04 (FR-04, NFR-02, NFR-03, NFR-04) — Streamed Q&A ends with one validated result or safe error, never unverified model output. JSON clients retain M4 Q&A and M5 synchronous financial behavior. Disconnect and expiry release capacity and interactive work without cancelling a background run.
- [x] AC-05 (FR-05, NFR-01, NFR-02) — Warm requests show cache hits and fewer expensive operations with identical outputs. Malformed/expired Redis entries and cache outage preserve canonical responses. Scope removal, projection updates and a committed amended fact cannot serve an earlier cache entry. Historical M5 report provenance is preserved.
- [x] AC-06 (FR-06, NFR-02, NFR-03) — Concurrent quota tests enforce each configured bucket across API instances. `429` includes positive `Retry-After`. Login limits run before password verification and ignore spoofed forwarded headers. Enabled limiter outage yields a sanitized `503`; status and saved reports remain available.
- [x] AC-07 (FR-07, NFR-02, NFR-03) — Logs connect admission and worker phases using stable IDs and durations. An opt-in trace collector receives only allowlisted metadata and available counts. Injected secrets, query text, email and private text are absent, and exporter failure leaves execution intact.
- [x] AC-08 (FR-08, NFR-05) — The documented commands run the required suites and the repeatable measurement writes actual sample counts, latency distributions, cache hits, avoided work, queue/run metrics, concurrency and job success to `docs/m6_performance.md` with clear limitations.

## 11. Constraints

- Keep the FastAPI modular monolith, existing Celery/Redis infrastructure, async SQLAlchemy, Chroma HTTP and the single LangGraph. Keep the locked dependency workflow.
- Use ownership-only authorization, typed and parameterized financial queries, Decimal arithmetic, and existing evidence and model safety rules. Keep model and tracing costs opt-in.
- Use locally scoped worker processes and fit the verification workflow on the developer's 8 GB machine. Start MinIO only when exercising tests or ingestion that requires it.
- Retain SSE as the streaming transport. Document the `201` to `202` contract change and the one-shot recovery command before M7 integration.

## 12. Assumptions and Risks

- A report stream carries stages and terminal status. The report body is fetched from its authorized URL. Document Q&A streams stages followed by a verified result. This satisfies streaming without exposing model drafts or requiring event replay.
- The reconciler must be supervised alongside the worker. Recovery bounds assume PostgreSQL is available and the reconciler is running. Delivery is at least once and duplicate provider calls can occur around process loss. Fencing ensures a single committed result.
- Admission scope records the selected-pair set. Worker attempts use the then-current eligible document projection and preferred facts. Completion applies the existing verification rules before persistence. A submission does not freeze SEC facts or document content.
- Versioned keys expire naturally. The global financial revision may lower cache hit rates after unrelated imports. Keep TTLs and initial quota defaults configurable and publish the measured impact before tuning.
- Login limiter opt-out is for development/test. Production deployments need a stable trusted-proxy boundary and Redis controls isolated from cache eviction. Langfuse endpoint access is optional; use a local test collector to verify the export contract.

## 13. Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-12-06
- Requirements Passed: 13/13
- Acceptance Criteria Passed: 8/8
- Tests Passed: 144/144 across two disjoint selections
- Blocking Issues: 0

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | The real Redis/PostgreSQL research suite exercised concurrent keyed admission, the same durable run ID on replay, and a `409` for a conflicting payload. The M5-seeded Alembic round trip preserved the completed resource IDs and report body. |
| AC-02 | PASS | The prefork fixture recovered an unpublished run, killed a worker after claim, reclaimed the lease, rejected the old generation, and completed one report despite duplicate publication. The research API regression verified rollback after an injected citation write failure. The attempt cap and changed admitted scope produced safe terminal failures. |
| AC-03 | PASS | The live Uvicorn test covered foreign-owner rejection, disconnect during an active run, reattachment, and the terminal status and cited report while progress Redis was unavailable. The same status reader applies the M5 saved-report visibility rules to completed events. |
| AC-04 | PASS | Live Q&A streams covered negotiation, one result event, capacity, cancellation, and JWT expiry before and during a stream. The route uses the M4 `answer_question` evidence checks in the ordinary execution path. M4 Q&A and M5 synchronous research regressions passed. |
| AC-05 | PASS | Real Redis tests exercised malformed rank values, projection changes, cache outage, an amendment racing a fact-cache hit, and selection removal. The fixture run produced identical read outputs and avoided repeated preliminary fact lookups, embeddings, and ranking work. The saved-report test retained historical evidence after an amendment. |
| AC-06 | PASS | Concurrent Redis clients enforced a shared bucket and returned positive `Retry-After` values. The login and admission HTTP tests confirmed password verification was skipped after quota exhaustion, forwarded headers were ignored on the direct test path, and limiter outage preserved authorized status reads. |
| AC-07 | PASS | The standalone watch subprocess emitted sanitized JSON on a reconcile failure. The loopback OTLP collector received exact token counts on the provider observations and no counts on the parent observation. It also confirmed redaction, omission of unavailable counts, and that an observation update failure left the provider response usable. |
| AC-08 | PASS | The standard backend commands ran without an import-path override. The documented module command resolved, and the repeated fixture benchmark produced valid JSON with 30 reads per route per cache condition and 24 completed reports across concurrency 1 and 4. The published methodology and baseline are in [M6 performance](../docs/m6_performance.md). |

### Validation Results

Commands ran from `backend/` with `PYTHONPATH` unset and used disposable service settings where applicable.

| Check | Command | Result |
|---|---|---|
| Locked dependencies | `uv sync --locked` and `uv sync --locked --extra observability` | Passed. |
| Default tests | `uv run --locked pytest --tb=short` | 106 passed. These overlap with the full regression selection below. |
| Core, research, retrieval, and M6 regression tests | `uv run --locked --extra observability pytest -m '(not postgres) or (postgres and not ingestion and not minio)' --tb=short` with `M6_MEASUREMENT_OUTPUT` set to a temporary path | 139 passed, including the fixture benchmark, standalone outage logging, and OTLP usage and redaction tests. |
| Ingestion and MinIO | `uv run --locked --extra observability pytest -m 'postgres and (ingestion or minio)' --tb=short` | 5 passed. |
| Benchmark CLI and collection | `uv run --locked --extra observability python -m app.ai.m6_measurement --help` and `uv run --locked --extra observability pytest --collect-only -q tests/test_m6_measurement.py -m 'postgres and m6'` | Both passed. The benchmark test collected without an import-path override. |
| Alembic | `uv run --locked --extra observability alembic upgrade head` and `uv run --locked --extra observability alembic check` | Passed. No new upgrade operations detected. |
| Lint, formatting, and whitespace | `uv run --locked --extra observability ruff check .`, `uv run --locked --extra observability ruff format --check .`, and `git diff --check` | Passed. |

### Issues Found

The four findings from the December 5 audit are resolved. No blocking issues remain.

| ID | Resolution |
|---|---|
| M6-V01 | The benchmark tests import helpers from the backend-local `app.ai` package. Default collection and Ruff pass. |
| M6-V02 | The documented `app.ai.m6_measurement` entry point delegates to the existing benchmark implementation. |
| M6-V03 | The standalone reconciler configures structured logging before entering either execution mode. Its regression test verifies the outage message without exposing the underlying exception. |
| M6-V04 | Research, document Q&A, and embedding adapters record available usage on their own observations before closing them. The local OTLP collector verifies reported counts, absent values, and redaction. |

### Verification Limitations

Verification used deterministic providers and a loopback OTLP collector. The
fixture benchmark confirmed reproducibility on the local stack. Its timings do
not establish hosted performance or costs. FastAPI still emits a dependency
deprecation warning for `opentelemetry._logs`.

### Final Verdict

M6 passed the local acceptance gate after resolving M6-V01 through M6-V04.
