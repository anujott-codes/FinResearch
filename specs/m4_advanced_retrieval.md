# M4 Advanced Retrieval and Cited Document Q&A

## Metadata

- Task: `m4_advanced_retrieval`
- Status: COMPLETED
- Created: 2026-12-03
- Dependencies: Completed M3 ingestion, PostgreSQL canonical chunks, Chroma 1.5.9, Gemini Embedding 2 at 768 dimensions, and operator-configured Gemini generation for hosted Q&A.

## 1. Objective

Give a workspace owner ranked passages from their published corpus and short, cited answers to qualitative document questions. Establish a dense baseline, compare it with BM25 plus reciprocal rank fusion (RRF), and measure the incremental effect of reranking. The milestone exits with an authenticated API, source locations that can be checked against originals, and reproducible retrieval measurements.

## 2. Current State

- [AGENTS.md](../AGENTS.md) calls for an in-memory workspace BM25 index, Chroma over HTTP, pre-ranking filters, staged evaluation, context construction, and cited document Q&A. The [M3 verification report](m3_data_ingestion_financial_facts.md#13-verification-report) records M3 as complete.
- `Workspace`, `Document`, and `DocumentChunk` in [models.py](../backend/app/db/models.py) already supply corpus version, collection UUID, vector identity, document publication configuration, chunk text and position, source URL, section, and locator. PDF rows have null company and year. Chroma holds vectors and metadata. PostgreSQL holds citation text.
- `selected_pair()` and `eligible_documents()` in [ingestion_jobs.py](../backend/app/services/ingestion_jobs.py) define M3 visibility. [Index publication](../backend/app/services/ingestion.py) advances `index_version` when a document is published. Workspace scope edits advance it when eligible documents change, and the [reset operation](../backend/app/workers/reconcile.py) invalidates publication before deleting Chroma data. A filing can be published even when its job fails for missing structured facts.
- `ChromaIndex` in [indexing.py](../backend/app/ai/indexing.py) manages collection writes and cleanup. `GeminiEmbedder.embed()` and `check_vectors()` in [embeddings.py](../backend/app/ai/embeddings.py) handle document embeddings. The API has no search, document Q&A, or source lookup routes. It already provides `Owner`, `Database`, workspace authorization, and sanitized validation errors.
- The six [M3 fixtures](../backend/tests/fixtures/m3/README.md) reconstruct financial statements. They support functional tests, while qualitative retrieval evaluation needs the full public filings. The existing deterministic test embedder supports integration plumbing and recovery tests.

## 3. Scope

### In Scope

- Workspace document search and evidence lookup.
- Dense retrieval, BM25, RRF, local reranking, and version-aware in-memory sparse storage.
- Context assembly and a single-turn document Q&A route with structured citations and an explicit insufficient-evidence result.
- Evaluation with labeled public questions, a checked-in methodology and measured results, and a backend runbook.

### Out of Scope

M5 financial fact lookup, arithmetic, planning, LangGraph, synthesis across research tasks, conversational state, reports and citation persistence. M6 streaming, background research, shared result caches, tracing and rate limiting. Frontend work, original document downloads, OCR, query decomposition and parent-child expansion.

## 4. Requirements

### Functional Requirements

- **FR-01.** Search and Q&A accept a trimmed question, optional typed filters, and a retrieval mode. Evidence lookup returns a single currently eligible chunk and its source. Owners can resolve evidence by canonical chunk UUID in the originating workspace.
- **FR-02.** All ranks and citations derive from published chunks matching the current workspace scope and request filters. Include published private PDFs when filters permit. An indexed 10-K remains eligible if structured fact ingestion failed.
- **FR-03.** Dense search uses the existing Gemini vector space and the published Chroma collection UUID. Constrain the candidate set before Chroma ranks it. Hydrate results from PostgreSQL.
- **FR-04.** Provide BM25 over the filtered corpus, RRF over the two independent ranked lists, and a selectable local reranking stage. Results are deterministic for a fixed candidate set and fixed retriever/model outputs.
- **FR-05.** Build bounded context from ranked canonical chunks. Return cited answer statements or an explicit insufficient-evidence response. Each emitted statement has at least one citation to a supplied passage with a validated supporting excerpt.
- **FR-06.** Record dense, hybrid and reranked Recall@5, MRR@5, and retrieval latency on the same labeled corpus and query set. Ship reproducible evaluation commands and document the selected default and its measured trade-off.

### Non-Functional Requirements

- **NFR-01.** Check bearer authentication and active ownership before cache access or external calls. Recheck ownership and publication version before sending Q&A context externally and before returning results. Prevent cross-workspace, stale-scope, and unpublished evidence leaks.
- **NFR-02.** Default hosted retrieval and Q&A to off. Hosted embedding sends only query text. Hosted Q&A sends the question and bounded authorized passages. Private passages require separate operator consent. Keep private contents, queries, storage identifiers and credentials out of logs and error payloads.
- **NFR-03.** Bound corpus size, in-memory state, candidate count, CPU concurrency, input/output size and request time. Offload synchronous ranking. Search works against already published projections while ingestion is disabled.
- **NFR-04.** Preserve existing API behavior and M3 index identity. A valid empty corpus returns an empty search or insufficient evidence. Dependency failures and incompatible projections return sanitized errors. Deployment and routine tests require no additional services or hosted model calls.

## 5. Technical Design

### API contract

Use the `/api/v1` prefix, existing bearer authentication and the existing error envelope. Set `Cache-Control: no-store` on successful retrieval and evidence responses, including empty responses.

| Method and path | Request | Success |
|---|---|---|
| `POST /workspaces/{workspace_id}/documents/search` | `SearchRequest` | 200 with `mode`, `index_version`, and ranked `passages` |
| `POST /workspaces/{workspace_id}/query` | `SearchRequest` | 200 with `mode`, `index_version`, `status` (`answered` or `insufficient_evidence`), `statements`, and `citations` |
| `GET /workspaces/{workspace_id}/evidence/{evidence_id}` | Workspace and chunk UUIDs | 200 with one canonical passage and source |

`SearchRequest` uses strict, bounded fields and forbids unknown keys. `query` has 1–1,000 characters after trimming. `top_k` is an integer from 1 to 5 with default 5. Optional `mode` is `dense`, `hybrid`, or `reranked`. Omission uses the operator-configured default. Optional `filters` has `companies` (supported tickers), `fiscal_years` (2022–2024), `document_type` (`sec_10k` or `uploaded_pdf`), and `section` (a trimmed label up to 200 characters). Validate nonempty, duplicate-free lists and normalize tickers consistently with workspace schemas. Values within each list are alternatives and filter fields intersect. Section is an exact case-insensitive match to the stored heading. A valid filter outside the selected scope returns an empty result. Company or year filters exclude PDFs, whose classification fields are null.

Both retrieval POST routes admit at most 16 KiB of encoded request bytes. FastAPI enforces this limit before JSON parsing and returns 413 for an oversized body, including streamed bodies without a declared length.

A passage includes `evidence_id`, `document_id`, `document_type`, `ticker`, `fiscal_year`, `section`, `content`, and source information. SEC sources include the stored URL and optional anchor with a correctly URL-encoded fragment. PDFs include the display filename and one-based page number, with no public URL. Preserve table headers, units, and newlines. Use nullable fields for unavailable metadata. Q&A citations use this same passage shape and include only cited passages. Each statement contains text and supporting `{evidence_id, quote}` pairs. Both arrays are empty for `insufficient_evidence`. The API supplies all source metadata.

Use 401 for invalid or missing credentials, 404 for an absent, deleting or foreign workspace or unavailable evidence UUID, and 422 for invalid input. Use 409 when a mid-request corpus change requires the client to retry or when a workspace exceeds the documented retrieval limit. Check the route's enable flag after authorization and return 503 if disabled. For an enabled route, handle an empty eligible set before checking provider availability. Use 503 for unavailable requested providers, a missing or incompatible Chroma projection, and invalid provider responses. A caller can request a different ranking mode explicitly. Each mode runs its specified stages so the response label accurately identifies the method.

### Canonical eligibility and consistency

- Keep route handlers thin. Implement typed service entry points equivalent to `search_documents(db, owner_id, workspace_id, request, clients)`, `get_document_source(db, owner_id, workspace_id, evidence_id)`, and `answer_question(db, owner_id, workspace_id, request, clients)`. Derive trusted identifiers from the authenticated dependency and the route. Keep shared eligibility in SQL by factoring a reusable statement or predicate out of `eligible_documents()` while preserving its existing callers and behavior.
- Obtain a consistent starting snapshot of active owner/workspace, `index_version`, `vector_config`, `vector_collection_id`, and canonical eligible chunks. Use a single PostgreSQL statement with the authorized workspace as the root and an outer join to eligible rows so an empty workspace remains distinguishable from an unauthorized one. A chunk must match its document's `published_config`. Require the existing selected company/year pair for SEC rows. Treat publication, rather than job or workspace readiness, as the eligibility signal.
- For a sparse-cache hit, read workspace ownership and version before loading cached data. Cache only entries built from an internally consistent snapshot. End database transactions before network I/O or CPU scoring. Use a fresh, owner-scoped version and projection read before Q&A context egress and final response. If the workspace is gone or hidden, return 404. If the snapshot changed, return 409. A verified empty result uses the same final check. Use a single owner-scoped eligibility read for evidence lookup. The consistency point is the final database check. An edit committed after a provider dispatch cannot revoke that dispatch.
- The Q&A path excludes private PDFs before ranking when the separate hosted Q&A consent is absent. Search and source lookup retain access to eligible PDFs for the owner. This permits public filing Q&A in a mixed workspace and yields insufficient evidence for a private-only request without consent.

### Dense, sparse, and reranked modes

1. **Dense.** Introduce an injectable query embedder with an explicit compatible document identity, dimensions and query-format version. Reuse the Gemini transport and shape checks for a single 768-dimensional query. Use the `task: search result | query: {query}` prefix and check that the vector is finite and nonzero. Keep M3 document inputs and projection identity compatible. Inspect the existing collection by name and verify its UUID, embedding metadata, and dimension against the published workspace. Extend `ChromaIndex` with a read-only query using `POST /{collection_uuid}/query`, a single vector in `query_embeddings`, the exact eligible chunk UUID allowlist in `ids`, and up to 20 results with distances. Chroma returns a nested result for each input vector. Validate the shape, UUIDs, unique IDs, and finite distances against the allowlist. If fewer hits arrive than requested for a known populated eligible set, serve only verified hits when at least one remains and document that limits are upper bounds. Zero hits for a nonempty published set trigger the projection error. Reuse the M3 recovery runbook. [Gemini retrieval input format](https://ai.google.dev/gemini-api/docs/embeddings#task-types), [Chroma 1.5.9 query payload](https://github.com/chroma-core/chroma/blob/1.5.9/rust/types/src/api_types.rs#L1909-L1918).
2. **Sparse.** Cache tokenized canonical rows and term frequencies in a per-process LRU keyed by workspace UUID and index version. Evict stale versions and cap the cache at two workspaces and 12,000 cached chunks total. Bound a workspace snapshot at 12,000 chunks plus one sentinel row. On overflow, fail with 409 and document how to narrow the workspace corpus. Apply filters before scoring and compute document frequencies and average document length only from the filtered subset. Implement Okapi BM25 with positive IDF `ln(1 + (N - df + 0.5)/(df + 0.5))`, `k1=1.2`, `b=0.75`, and a case-folded letter/digit tokenizer that retains tickers and fiscal-year terms. Score only documents sharing a term with the query. Return up to 20, with chunk UUID as tie-breaker.
3. **Hybrid.** Fuse one-based ranks using the sum of `1/(60 + rank)` across lists, keyed by chunk UUID. Resolve ties by UUID. Use the full fused set of at most 40 as input to reranking, and return the first `top_k` for hybrid. For dense ties, sort equal distances by UUID among returned candidates. Candidate selection remains approximate in Chroma.
4. **Reranked.** Evaluate local FlashRank `ms-marco-TinyBERT-L-2-v2` after the dense and hybrid runs. Reuse a process-local model initialized from operator-provisioned weights, with at most 512 input tokens per query/passage pair. Preserve RRF order for equal scores and retain canonical IDs. Validate outputs as a permutation of the candidate IDs with finite scores. Initialize or rerank off the event loop. Missing weights or a failing model yield 503 for this mode. Test Python 3.12 support on macOS arm64 and the Linux target before locking the optional dependency. Document the exact model artifacts, their license, checksum, and setup. Disable model downloads at request time. [FlashRank upstream model and CPU support](https://github.com/PrithivirajDamodaran/FlashRank).

### Context and Q&A

- Use up to five ranked passages in rank order. Remove exact content-hash duplicates for context, preserving the first citation. Add whole passages with their evidence IDs and necessary attribution. Limit evidence text to 6,000 UTF-8 bytes, skipping a whole passage if it does not fit. Keep instructions and untrusted evidence in distinct fields or sections. Ask the model to answer only from the supplied passages, include exact supporting excerpts, abstain when support is missing, and avoid calculations. Supply no tools, URL fetching, storage details, or conversation history.
- Define a small injectable answer-generator interface with one Gemini implementation over asynchronous HTTP, structured JSON output, and Pydantic validation of the response. Use the operator-selected Gemini model that supports structured outputs. Enforce at most 8,192 input tokens using that model's counting endpoint for the complete model input, including instructions, and at most 800 output tokens. If the counted prompt is oversized, drop the lowest-ranked passage and recount once if context remains. If it still exceeds the budget or no context remains, return insufficient evidence. Revalidate the snapshot before each provider dispatch that includes passages. With zero context, skip both provider calls. Generate at most once. [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output), [Gemini token counting](https://ai.google.dev/gemini-api/docs/tokens).
- Accept at most five statements, each at most 500 characters, with one to three distinct supporting evidence IDs and exact quotes of 1–240 characters. Validate quotes against the exact context text using only whitespace normalization, reject references outside that context, and derive all citations server-side. Treat missing, malformed, or uncited model output as 503. Schema and excerpt validation establish provenance. Human review during evaluation checks whether the excerpts substantively support the statements. An explicit model abstention yields `insufficient_evidence`.

### Operations and configuration

- Add isolated retrieval settings using the existing `CHROMA_URL` and `GEMINI_API_KEY`, plus `RETRIEVAL_ENABLED=false`, `RETRIEVAL_MODE=hybrid`, `RETRIEVAL_RERANKER_CACHE_DIR`, `DOCUMENT_QA_ENABLED=false`, `DOCUMENT_QA_MODEL`, and `ALLOW_HOSTED_PRIVATE_QA=false`. Specify a model directory only for reranking. Existing ingestion settings retain their meaning. Evidence lookup is database-only. An enabled search sharing a published projection can run with the worker and ingestion off.
- Document that enabling retrieval permits hosted processing of question text even in public-document mode. Operators should only enable it for queries they are authorized to send. Enabling private Q&A additionally attests to permission to send those passages and a billing-enabled Gemini project, and requires the existing `ALLOW_HOSTED_PRIVATE_PDFS` flag. Document terms and possible charges before enabling hosted paths. Routine tests inject both providers. [Gemini API data use terms](https://ai.google.dev/gemini-api/terms).
- Bound search to 20 seconds and Q&A to 35 seconds total, including dependency calls and queueing after route entry. Set explicit timeouts on outbound HTTP and allow no automatic retries on the interactive path. Limit process-local ranking and sparse-cache builds to two concurrent CPU jobs. Keep the concurrency slot until the thread finishes even if its client request times out. Coalesce concurrent cache misses for the same workspace snapshot. Return sanitized errors and do not log user text, source text, or raw provider responses. Keep no persistent query, prompt, or answer cache.
- Reuse the current Compose deployment and schema. Add no migration. Per-process sparse state rebuilds from PostgreSQL when a workspace is first used or its eligible corpus changes.

## 6. File-Level Changes

Paths are relative to the repository root. New paths are proposed implementation files.

| File Path | Action | Description |
|---|---|---|
| `backend/app/api/retrieval.py`, `backend/app/schemas/retrieval.py` | CREATE | Search, evidence, Q&A routes, and typed contracts |
| `backend/app/services/retrieval.py` | CREATE | Owner-scoped canonical snapshots, search and source handling |
| `backend/app/services/document_qa.py` | CREATE | Grounded answer orchestration and output validation |
| `backend/app/ai/retrieval.py`, `backend/app/ai/reranking.py` | CREATE | Tokenization, BM25 cache, RRF, and optional local reranker |
| `backend/app/ai/answers.py` | CREATE | Typed answer adapter and Gemini generation transport |
| `backend/app/ai/embeddings.py`, `backend/app/ai/indexing.py` | MODIFY | Query embedding and read-only Chroma operations |
| `backend/app/services/ingestion_jobs.py` | MODIFY | Share the existing eligibility predicate |
| `backend/app/main.py`, `backend/app/core/config.py`, `.env.example` | MODIFY | Router registration, safe errors, and settings |
| `backend/pyproject.toml`, `backend/uv.lock` | MODIFY | Optional reranker dependency and retrieval integration marker |
| `backend/app/ai/evaluation.py`, `backend/tests/fixtures/m4/questions.json` | CREATE | Runnable evaluator and labeled public questions |
| `backend/tests/test_retrieval.py`, `backend/tests/test_retrieval_api.py`, `backend/tests/test_document_qa.py` | CREATE | Algorithm, HTTP, isolation, and failure tests |
| `backend/README.md` | MODIFY | Setup, privacy controls, request examples, verification and recovery |
| `docs/m4_retrieval_evaluation.md` | CREATE | Corpus manifest, measured rows, review notes, and default-mode decision |

## 7. Implementation Plan

- [x] Establish the typed search, evidence and filter contracts. Implement canonical eligibility, consistent snapshots, and ownership tests.
- [x] Add query embedding and read-only constrained Chroma queries. Prove existing projections work without reindexing and verify the real server applies the allowlist before ranking.
- [x] Freeze the evaluation corpus and labels. Record the dense baseline before tuning other stages.
- [x] Add the versioned sparse cache, BM25, and fusion. Compare against the frozen dense baseline.
- [x] Add and measure local reranking. Verify native dependencies and model artifact setup. Preserve hybrid as the initial default unless the measured results justify changing it. Record the final choice.
- [x] Implement context construction, opt-in hosted Q&A and citation validation. Exercise success, abstention, prompt injection, private-PDF controls, and in-flight corpus changes.
- [x] Run the verification commands, record measured results and source checks, and complete the backend runbook.

## 8. Edge Cases and Failure Handling

| Case | Expected behavior |
|---|---|
| Workspace empty, filtered set empty, or only unpublished documents | When the requested route is enabled, search returns an empty list and Q&A abstains. Skip all external calls. |
| Indexed SEC document with missing financial fact coverage | Retrieve its published chunks while its selected pair remains in scope. |
| Old configuration, failed partial vector writes, removed company/year, or foreign workspace | Exclude these chunks before dense and sparse ranking. A direct request for their evidence returns 404. |
| Scope changes, ingestion publishes, or reset runs during retrieval or generation | End the response with 409 on version or projection change. Return 404 if ownership/visibility is lost. |
| Chroma missing or replaced, malformed vectors or ranks, provider timeout, saturation | Return a sanitized 503 when the requested stage cannot complete safely. Follow M3 reset/re-ingestion guidance for projection loss. |
| Question shares no lexical term or all filtered texts tokenize to empty | Sparse returns no ranks. Hybrid can use the dense ranks. |
| Citations outside the prompt, fabricated source metadata, invented quotes, oversized model output | Reject invalid output. Build citation metadata from canonical rows. |
| Duplicate passages, many uploads, or oversized context | Deduplicate context, enforce limits, and preserve whole table passages. Published corpora above the documented snapshot bound return 409. |

## 9. Testing Strategy

- **Unit.** Use known BM25 and RRF rank orders and tie cases. Test list intersections, null PDF metadata, versioned cache invalidation and capacity, empty/tokenless cases, candidate ID validation, query REST payload, and reranker permutation checks. Verify full-table context, citation/quote validation, context-only IDs, explicit abstention and token bounds. Use mocked providers and deterministic rankings.
- **Integration.** Reuse `auth_env` and the disposable PostgreSQL test database. Exercise bearer and two-owner isolation across all routes, filtered dense and sparse ranks, selected pair removal/reselection, partially published projections, an indexed filing with missing metrics, cache invalidation and evidence lookup. Drive changes between authorization, ranking, context dispatch and response with deterministic barriers. Use the real pinned Chroma image for an allowlist case where excluded vectors would otherwise fill the top ranks and for a replaced collection case. Seed projection fixtures using existing M3 test patterns. No additional Redis, MinIO or worker is required for M4-specific integration tests.
- **Regression.** Run the existing unit, PostgreSQL, MinIO and complete ingestion suites with their documented prerequisites. Exercise already indexed documents and the M3 reset/rebuild behavior. Keep the current Alembic head compatible.
- **Manual.** On a disposable workspace, request Microsoft FY2024 risk evidence, inspect its original filing anchor or section, and compare direct evidence lookup with the returned passage. Check a private PDF page citation with the operator controls exercised through test doubles or permitted test content. Compare empty and populated workspaces and confirm that a second owner receives 404.

From `backend/`, use the lockfile and the test prerequisites in the [backend runbook](../backend/README.md#verify-m3). `retrieval` is a new marker for the tests that require the M4 PostgreSQL and disposable Chroma instances, with `TEST_CHROMA_URL` following the existing test convention.

```sh
uv sync --locked
uv run --locked pytest
uv run --locked pytest -m 'postgres and retrieval'
uv run --locked pytest -m 'postgres and not minio and not ingestion and not retrieval'
uv run --locked pytest -m 'postgres and minio and not ingestion'
uv run --locked pytest -m 'postgres and ingestion'
uv run --locked ruff check .
uv run --locked ruff format --check .
```

### Reproducible evaluation

- Build a disposable, SEC-only workspace from all six full AAPL/MSFT FY2022–2024 filings using normal M3 ingestion. Before collecting scores, freeze the filing accessions and original hashes, published parser/chunker/embedding identity, and at least 18 answerable questions plus at least four out-of-corpus or out-of-scope questions. Include paraphrased qualitative questions, exact-term lookups, and filtered same-topic or wrong-year distractors. Label positive cases with ticker, fiscal year, accession and one or more relevant canonical chunk content hashes. Validate each label against source anchors/sections and the exact parser output. Resolve labels to workspace-local evidence IDs at runtime, failing on unmatched labels. Check in labels and source references. Keep filing bytes in the existing storage.
- For `sec-six-v2`, fingerprint every canonical chunk in position order, including the exact text hash, section and full locator. Keep the freeze-time raw hashes for provenance. Check the complete canonical fingerprints and labels with `--validate-only` before evaluating a clean workspace. The preflight reports its observed raw hashes and uses PostgreSQL alone.
- Implement `python -m app.ai.evaluation --workspace-id UUID --questions tests/fixtures/m4/questions.json --modes dense hybrid reranked` as an opt-in local evaluator that uses the same retrieval service with a trusted existing owner context. Support a single mode for the first dense run. Reuse a fixed query embedding per question across modes for the ranking comparison. Repeat latency runs through the normal embedding path without shared query caches. Record corpus and label versions, model and settings, sample/run counts, warm/cold methodology, P50/P95 wall time, and any provider or hardware limitations.
- Compute Recall@5 as relevant labeled passages in the top five divided by labeled relevant passages, and MRR@5 as the reciprocal rank of the first relevant result or zero. Report means over answerable questions. Record abstention outcomes for negative questions and manually check source validity and statement support on at least six representative Q&A cases. Record denominators and observed failures. The deterministic fixture suite tests correctness. The measured comparison uses real public embeddings and the local reranker. M4 requires completed measurements and an explained default, regardless of whether reranking wins. Live provider calls in the evaluation are explicit and use public questions and evidence.

## 10. Acceptance Criteria

- [x] **AC-01 (FR-01, NFR-01).** An authenticated owner can search, ask and resolve a returned UUID through the documented routes. Invalid input returns 422. A second owner receives 404 and triggers zero provider calls. Evidence responses contain usable SEC section/anchor or PDF page provenance and have no store keys.
- [x] **AC-02 (FR-02, FR-03, NFR-01).** Tests show dense and sparse exclude unpublished, stale, removed, filtered and foreign evidence before ranking. Constrained dense returns eligible results when excluded vectors would occupy the top ranks. Missing SEC fact coverage leaves published text searchable. Scope changes, reset and deletion during a request return the documented status.
- [x] **AC-03 (FR-04, NFR-03).** Deterministic tests prove BM25 and RRF rank and deduplication behavior, reranker handling, cache invalidation and capacity. Real Chroma tests use the pinned image. Reranking runs locally from provisioned weights without request-time downloads.
- [x] **AC-04 (FR-05, NFR-01, NFR-02).** Tests show bounded context, canonical citation mapping, validated quotes, valid abstention, and safe rejection of malformed or fabricated citations. Private content reaches hosted generation and token counting only with both private flags enabled. Logs and error payloads omit sensitive text and secrets.
- [x] **AC-05 (FR-06).** The checked-in label set and runbook reproduce a recorded dense, hybrid and reranked comparison on the same six-filings corpus with Recall@5, MRR@5, P50/P95, qualitative support checks, and a documented default choice.
- [x] **AC-06 (NFR-03, NFR-04).** Empty, disabled, incompatible, timeout and oversized-corpus cases follow the contract. Existing M1–M3 regression checks and Ruff pass, and search can query an existing compatible workspace with the worker stopped.

## 11. Constraints

Use the existing modular monolith and Python 3.12. Keep PostgreSQL authoritative, use the centralized Chroma HTTP server, and retain collection-per-workspace. Preserve public/private ownership and the existing index recovery procedure. Use typed, parameterized SQL and the locked environment. Existing M3 SQL and stored originals need no conversion. If a material architecture decision changes during implementation, record it in an ADR and update AGENTS.md as prescribed.

## 12. Assumptions and Risks

- The existing M3 Gemini embeddings are compatible with the search-query input format. The first-stage live smoke and dense benchmark verify this assumption. A genuine projection mismatch follows the documented M3 reset and rebuild.
- The prototype's 12,000-chunk bound is a memory safeguard for the developer laptop. Measure corpus size and record any contention or truncation observed. The public workspace fits the bound if all six filings respect M3's per-document chunk cap.
- FlashRank is the proposed local candidate. It needs a verified ONNX wheel and licensed, provisioned model artifacts. The implementation should record any compatibility issue before selecting a different local reranker. The default is decided by measured retrieval quality and latency.
- The operator chooses and authorizes the hosted generation model. A real quality comparison also requires a provisioned Gemini embedding credential and all six full indexed filings. Local integration tests can pass independently. The evaluation requirement remains open until real scores are recorded.
- Canonical chunk UUIDs can change after an index configuration rebuild. Evidence lookup describes current eligibility. Long-lived citation retention and general numerical or semantic verification belong to later milestones.

## 13. Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-12-04
- Requirements Passed: 10/10
- Acceptance Criteria Passed: 6/6
- Tests Passed: 105/105
- Blocking Issues: 0

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | The full suite rechecked owner permission, foreign access, field validation, source lookup, and SEC and private PDF provenance. |
| AC-02 | PASS | Real Chroma honored the canonical allowlist. The full suite covered partial publication, scope edits, missing structured facts, and reset. |
| AC-03 | PASS | BM25, fusion, cache and reranker tests passed. The live v2 replay scored with the provisioned FlashRank weights. |
| AC-04 | PASS | Tests covered evidence budget, quote validation, source binding, abstention, and both PDF privacy flags. The v2 review checked seven public cited answers and recorded the model limitations. |
| AC-05 | PASS | A new workspace passed all six v2 fingerprints and all 18 positive labels with Gemini off and Chroma unreachable from the preflight. The subsequently authorized live run produced all three ranking and latency rows. [Evaluation report](../docs/m4_retrieval_evaluation.md#clean-replay-for-sec-six-v2). |
| AC-06 | PASS | Both retrieval POST routes returned 413 for oversized declared-length and streamed bodies before invoking dependencies. Exactly 16 KiB succeeded in the boundary test. The full suite also verified the prior corpus, dependency and cross-milestone behavior. |

### Validation Results

| Check | Command or procedure | Result |
|---|---|---|
| Full suite | From `backend/`, `uv run --locked --extra reranking pytest -o addopts= --tb=short` with disposable PostgreSQL, Chroma, Redis, and MinIO | PASS. 105 tests passed in 43.90 seconds. |
| Focused regression suite | From `backend/`, `.venv/bin/python -m pytest tests/test_m4_evaluation.py tests/test_retrieval.py` | PASS. 25 tests passed. |
| Static checks | `backend/.venv/bin/ruff check backend`, `backend/.venv/bin/ruff format --check backend`, `uv --directory backend lock --check --offline`, and `git diff --check` | PASS. |
| Clean corpus preflight | Normal M3 ingestion into a new SEC-only workspace, followed by `python -m app.ai.evaluation --workspace-id <workspace-id> --validate-only` | PASS. All six filings published on their first attempt. The 2,382 canonical chunks and all 18 positive labels matched. All observed raw hashes differed from v1. |
| Live evaluation | `python -m app.ai.evaluation --workspace-id <workspace-id> --modes dense hybrid reranked --qa --interval 1` and six supplemental Q&A checks | PASS. Three ranking rows recorded, four negative cases abstained, and ten returned citation records were checked against the original stored filings. |

### Issues Found

| ID | Related requirement | Finding and resolution | Blocking |
|---|---|---|---|
| M4-V03 | FR-06, AC-05 | RESOLVED. The v1 raw hashes had drifted on fresh downloads. The evaluator now checks versioned fingerprints of the full ordered canonical corpus, retains both freeze-time raw hashes, and reports raw hashes from each replay. The database-only clean preflight passed before scoring. | NO |
| M4-V04 | NFR-03, AC-06 | RESOLVED. Search and Q&A now cap encoded request bodies at 16 KiB with FastAPI's route-level limit. Tests cover declared and streamed overflow, authentication independence, and early stream cutoff. | NO |
| M4-V01 | FR-05, AC-04 | The prior supplier-risk response exceeded the quote limit. In the v2 review, five positive attempts returned retrieval-unavailable errors. Those cases remain visible in the evaluation record. | NO |
| M4-V02 | FR-05, AC-04 | Exact excerpt checks establish provenance. Manual review identified a v2 Azure claim about actual use where the excerpt established service availability. | NO |

### Verification Limitations

The v2 metrics are from one macOS arm64 run with hosted providers and overlapping local integration test activity. Private-passage controls were covered with test doubles. The v1 benchmark remains a separate historical run.

### Final Verdict

Both blocking findings are resolved. The clean canonical replay and the full backend suite support completing M4. Hybrid remains the default based on the measured v2 ranking and latency.
