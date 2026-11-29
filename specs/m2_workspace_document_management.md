# M2 — Workspace and document management

## Metadata

- Task: m2_workspace_document_management
- Status: COMPLETED
- Created: 2026-11-29
- Dependencies: M1 backend and authentication, Python 3.12 with uv, PostgreSQL, and a local MinIO service introduced by M2.

## 1. Objective

Let authenticated users create and manage their own research workspaces, select supported companies and fiscal years, and upload and list private PDFs. PostgreSQL holds workspace and document metadata. A private MinIO bucket stores original bytes. The milestone exit gate is a working owner upload and list flow, with cross-user access denied and workspace deletion accounting for stored originals.

## 2. Current State

- The M1 spec records completed verification. `backend/app/main.py` includes the health and auth routers and provides sanitized 422 and database 503 responses.
- `backend/app/api/auth.py` provides `get_user_id` for bearer JWT validation. Its `me` handler also verifies that the JWT subject still exists. `backend/app/db/session.py` provides `get_session` and manages the async engine in the app lifespan.
- `backend/app/db/models.py` defines `Base`, `User`, and `RefreshSession`. Alembic targets `Base.metadata` and currently ends at `0002_refresh_sessions`.
- `docker-compose.yml` runs PostgreSQL 17 with a named volume and a loopback port. `backend/app/core/config.py` reads typed settings from root `.env`. The backend has a uv lockfile, Ruff, ordinary Pytest tests, and a `postgres` suite using a disposable database.
- The repository has no workspace or document routes, tables, multipart dependency, or object-store integration. AGENTS.md §12 defines M2. Its §14 records the original project starting point.

## 3. Scope

### In Scope

Authenticated company catalog, owner-only workspace CRUD, company and year selection, private single-PDF upload and metadata listing, PostgreSQL migrations, local MinIO setup, and storage cleanup for workspace deletion.

### Out of Scope

SEC import, ingestion endpoints or jobs, PDF extraction or OCR, embeddings and retrieval, financial facts, collaborator roles, frontend, document download or presigned URLs, individual document deletion, and cloud deployment.

## 4. Requirements

### Functional Requirements

- **FR-01** Provide an authenticated catalog with AAPL (CIK `0000320193`), MSFT (CIK `0000789019`), and FY2022–2024.
- **FR-02** Create, list, read, patch, and delete owned workspaces. Persist a name and the Cartesian product of selected companies and fiscal years. A create or scope update must commit atomically with its selection rows.
- **FR-03** Require an existing user authenticated by the M1 bearer flow for each M2 endpoint. Return 401 for missing or invalid authentication and the same 404 for a missing or foreign workspace on every workspace route.
- **FR-04** Accept one validated multipart PDF at a time, persist the exact original bytes in the private bucket, and return 201 with metadata only after storage and the final database commit succeed. Store size and SHA-256 for later verification.
- **FR-05** List persisted PDFs only for the authorized workspace. Include only completed uploads and return an empty list for an active workspace without completed uploads.
- **FR-06** Delete a workspace, all its selection and document rows, and its stored originals. If object cleanup fails, preserve the information needed for the owner to retry and keep the workspace inaccessible through normal reads and writes.

### Non-Functional Requirements

- **NFR-01** Bound multipart body size and file size even without Content-Length. Validate PDF filename, declared media type, and basic content markers. Generate keys from server-controlled UUIDs. Keep filenames, credentials, bucket locations, keys and SDK details out of operational error responses and logs.
- **NFR-02** Use async SQLAlchemy and offload synchronous SDK I/O. Bound SDK timeouts and retries. Handle partial writes and an upload/delete race without exposing incomplete documents or returning successful deletion while known cleanup is outstanding.
- **NFR-03** Support PostgreSQL upgrades from M1 and from an empty database, with reversible M2 schema changes and no Alembic drift. Preserve existing health and auth behavior and retain PostgreSQL-only startup.
- **NFR-04** Provide reproducible local storage setup and disposable integration tests. Bind MinIO to loopback, use persistent storage and a private bucket, and keep real credentials untracked.

## 5. Technical Design

### API contracts

All paths below use the `/api/v1` prefix and an `Authorization: Bearer` header. Reuse `get_user_id`, `get_session`, and the existing validation error shape. Add a reusable existing-user dependency for M2. Scope workspace queries and locks by both workspace ID and authenticated owner ID. Never accept a caller-supplied owner or storage locator.

| Method | Path | Success |
|---|---|---|
| GET | `/companies` | 200 with `companies` (objects with `ticker`, `name`, `cik`, sorted by ticker) and `fiscal_years` (ascending integers). |
| POST | `/workspaces` | 201 with the created workspace. |
| GET | `/workspaces` | 200 with `{items: [...]}` of owned active workspaces. |
| GET | `/workspaces/{workspace_id}` | 200 with the owned active workspace. |
| PATCH | `/workspaces/{workspace_id}` | 200 with the updated workspace. |
| DELETE | `/workspaces/{workspace_id}` | 204 with no response body after cleanup. A request for an already removed ID returns 404. |
| POST | `/workspaces/{workspace_id}/documents` | 201 with document metadata. Use `multipart/form-data` with one file part named `file`. |
| GET | `/workspaces/{workspace_id}/documents` | 200 with `{items: [...]}` for completed uploads in the owned active workspace. |

- **Workspace input.** `name` is trimmed and must have 1–120 characters. `companies` and `fiscal_years` are nonempty unique lists. Normalize ticker strings by trimming and uppercasing before checking membership and duplicates. Fiscal years are strict JSON integers. Reject unknown fields. PATCH must supply at least one supported field and reject explicit nulls. If either selection list changes, replace the product using the supplied list and the current value of the omitted list. Scope updates preserve private PDFs, which belong to the workspace independently of its selected companies and years.
- **Workspace output.** `id`, `name`, `companies` (sorted normalized tickers), `fiscal_years` (ascending), `status`, `created_at`, and `updated_at`. M2 returns `pending` because nothing is indexed.
- **Document output.** `id`, `workspace_id`, `filename`, `content_type`, `size_bytes`, `document_type` (`uploaded_pdf`), `status` (`uploaded`), and `created_at`. Bucket, key, SHA-256 and internal states remain in PostgreSQL.
- **Lists.** Both collections accept `limit` (default 50, range 1–100) and `offset` (default 0, nonnegative), ordered newest first by `created_at DESC, id DESC`. No count query is required.
- **Errors.** Return 422 for invalid JSON fields, path/query validation, missing/extra parts, empty files, or unsafe filenames. Return 400 for malformed multipart framing, 413 for either size limit, 415 for incorrect request or file media type or failed PDF marker checks, and sanitized 503 for database/storage unavailability. Pending deletion gives normal workspace reads/writes the same 404 as a missing workspace. The owner can still retry DELETE. Return `WWW-Authenticate: Bearer` for invalid access tokens as in M1. Return `Cache-Control: no-store` for successful workspace and document reads and writes.

### PostgreSQL schema

Add a single Alembic revision after `0002_refresh_sessions`. Keep ORM definitions in `app/db/models.py` so Alembic discovery continues to use `Base.metadata`. Use named constraints, UUID identifiers, and timezone-aware timestamps.

| Table | Fields and constraints |
|---|---|
| `companies` | UUID PK, unique normalized ticker, display name, unique ten-digit CIK. Seed Apple Inc. and Microsoft Corporation in the migration. Keep fiscal-year bounds centralized in the API/domain and mirrored by a DB check. |
| `workspaces` | UUID PK, indexed `owner_id` FK to `users` with RESTRICT to avoid bypassing object cleanup, name, status default `pending`, `index_version` default 0 with a nonnegative check, nullable `deletion_started_at`, created/updated timestamps. |
| `workspace_companies` | Composite PK `(workspace_id, company_id, fiscal_year)`. Workspace FK cascades, company FK restricts deletion, fiscal year check 2022–2024. |
| `documents` | UUID PK, indexed workspace FK with cascade, nullable company FK and fiscal year for future SEC sources, document type, nullable source URL/accession number, safe display filename, media type, byte count, uniquely constrained storage key, SHA-256 hex, status, created/updated timestamps. M2 writes `uploading` and `uploaded`. Require positive byte count and the M2 upload fields for `uploaded_pdf` rows. |

Use workspace scope and status filters before pagination. Update `workspaces.updated_at` when PATCH succeeds, including scope-only changes. Delete in dependency order in the downgrade. The downgrade removes M2 database metadata and requires explicit backup or disposal of the separate bucket before use on a non-disposable environment.

### Upload and deletion

1. Resolve the active workspace before parsing the upload. Enforce a 10 MiB file limit and a 10 MiB + 64 KiB limit for the complete multipart envelope. Check a supplied Content-Length for early rejection and count actual bytes while consuming ASGI body chunks. Cap multipart parts, close temporary files on every path, and use bounded chunk reads from a spooled file to validate and hash it. A chunked body and a request with an understated Content-Length must still hit the body limit.
2. Accept `application/pdf` and a case-insensitive `.pdf` extension. Require a PDF version header at byte zero and `%%EOF` within the final 1 KiB. These signatures are a lightweight content check. Reject blank names, names over 255 characters, path separators, and control characters. Use `workspaces/{workspace_id}/documents/{document_id}.pdf` as the key. Rewind the spooled file before sending it to storage.
3. Lock and recheck the active workspace, then commit an `uploading` row with its storage key. In a new transaction, reacquire the owner-scoped workspace lock and confirm it is active and the reservation still exists. Hold the lock through the bounded PUT and final metadata commit to serialize against deletion. Change the row to `uploaded` only after PUT succeeds. If PUT or the final transaction fails, expose neither the pending row nor its key through the API. Keep the committed reservation for cleanup, including when the outcome of PUT or commit is uncertain. A fresh upload creates a fresh ID, even if the bytes match.
4. DELETE acquires the owner-scoped workspace lock and commits `deletion_started_at` before touching the bucket. Reacquire the lock, then remove objects for all document rows including pending uploads. Delete missing objects idempotently. Remove the database workspace and its dependent rows only after cleanup succeeds. On a reported storage error preserve the marker and metadata, return 503, and retry cleanup on the next DELETE. A crash after some deletes is recoverable by replaying the deletes. An upload cannot begin a PUT after the marker commits.
5. Document an operator reconciliation procedure for interrupted uploads and ambiguous remote write outcomes. With writes paused and outstanding requests drained, compare private workspace prefixes with PostgreSQL metadata, confirm committed uploads before removing anything, and remove stale `uploading` objects and rows or orphan keys. Explain how to retry pending workspace deletion. Keep reconciliation manual in M2.

### Storage and configuration

- Use a small typed storage adapter with async `put(key, stream, size, content_type)` and `delete(key)`. Wrap the synchronous Boto3 operations in thread offloading and map expected SDK/config errors to a storage-specific exception, including storage I/O errors that might otherwise match the existing database exception handler. Suggested initial SDK limits are 3 seconds to connect, 10 seconds idle read, and two total attempts. Keep the upload stream alive until the offloaded operation finishes. Reuse the adapter contract in tests.
- Add `StorageSettings` using the existing root env-file convention. Configure `STORAGE_ENDPOINT_URL`, `STORAGE_REGION`, `STORAGE_BUCKET`, `STORAGE_ACCESS_KEY_ID`, and `STORAGE_SECRET_ACCESS_KEY`. Redact secrets. Use path-style addressing for local MinIO and resolve configuration lazily for routes that need storage. A health request, auth request, metadata list, or workspace without objects should work without MinIO.
- Add single-node MinIO with a verified pinned image compatible with the project’s arm64 development machine, named volume, health check, and loopback API port (default 9000). Keep MinIO variables optional at Compose interpolation time so existing PostgreSQL-only commands still work with an M1 environment file. Document an idempotent local bucket bootstrap after readiness, anonymous access disabled, and credentials limited to that bucket for app operations. Provision the dedicated M2 bucket without versioning or object lock so a key deletion removes the original. Version-aware cleanup is a later storage design decision. [MinIO Compose reference](https://github.com/minio/minio/blob/master/docs/orchestration/docker-compose/docker-compose.yaml), [S3 DeleteObject semantics](https://docs.aws.amazon.com/en_en/AmazonS3/latest/API/API_DeleteObject.html)
- Add `python-multipart` and `boto3` as bounded runtime dependencies and update `backend/uv.lock`. Confirm the locked SDK and pinned image work together on real MinIO, including upload, deletion, health check and bucket bootstrap.

## 6. File-Level Changes

| File Path | Action | Description |
|---|---|---|
| `backend/app/db/models.py` | MODIFY | Add workspace, company, selection and document mappings. |
| `backend/alembic/versions/0003_workspaces_documents.py` | CREATE | Add schema, constraints, indexes and catalog seeds. |
| `backend/app/api/workspaces.py` | CREATE | Company catalog and workspace endpoints. |
| `backend/app/api/documents.py` | CREATE | Workspace-scoped upload and list endpoints, including bounded multipart input. |
| `backend/app/api/dependencies.py` | CREATE | Reusable existing-user check and typed storage dependency. |
| `backend/app/schemas/workspaces.py` | CREATE | Catalog and workspace request/response contracts. |
| `backend/app/schemas/documents.py` | CREATE | Public document metadata contracts. |
| `backend/app/services/workspaces.py` | CREATE | Owner-scoped queries, selection updates and deletion lifecycle. |
| `backend/app/services/documents.py` | CREATE | File validation, hashing, upload lifecycle and listing. |
| `backend/app/services/storage.py` | CREATE | Typed S3-compatible storage adapter and error mapping. |
| `backend/app/main.py`, `backend/app/core/config.py` | MODIFY | Register routers and add typed storage configuration. |
| `backend/pyproject.toml`, `backend/uv.lock` | MODIFY | Lock new runtime dependencies and register storage test marker. |
| `docker-compose.yml`, `.env.example` | MODIFY | Add local MinIO and document its settings. |
| `backend/tests/test_workspace_documents.py` | CREATE | PostgreSQL API, isolation, migration and injected storage failure coverage. |
| `backend/tests/test_upload_validation.py` | CREATE | PDF validation and multipart/body limit tests. |
| `backend/tests/test_storage_minio.py` | CREATE | End-to-end upload and delete against the private test bucket. |
| `README.md`, `backend/README.md` | MODIFY | Document M2 setup, API checks, limits and cleanup/retry procedures. |
| `docs/adr/0001-private-document-storage.md` | CREATE | Record the cross-store operation order, retries and remaining failure windows. |

## 7. Implementation Plan

- [x] Add and verify the M2 schema, seeds and migration on a disposable PostgreSQL database.
- [x] Implement the authenticated catalog and workspace create, list, read and patch flows. Verify scope validation and isolation before integrating storage.
- [x] Add MinIO, the configurable storage adapter, bucket setup and real-store smoke coverage.
- [x] Implement bounded PDF upload, reservation/commit and owner-scoped metadata listing.
- [x] Implement retryable workspace deletion using the shared workspace lock, and verify storage failure, commit failure and concurrent upload/delete cases.
- [x] Update documentation and the ADR. Run the locked test, migration, lint, format and local service checks, then record actual results.

## 8. Edge Cases and Failure Handling

| Scenario | Expected behavior |
|---|---|
| Duplicate normalized tickers or duplicate years, empty scope, unsupported values, empty PATCH or explicit null | 422. No partial scope change. |
| Foreign workspace ID, including document listing, upload or deletion | 404. No object-storage call. |
| Empty, oversized, malformed or mislabeled file | Reject before creating document metadata or an object. Enforce the envelope limit before unbounded multipart buffering. |
| Storage PUT fails or a final DB commit fails | No 201. A completed commit may be observable after an ambiguous connection failure. In other cases the hidden reservation tracks the object for cleanup. |
| Delete fails after removing some objects | Return 503, hide the workspace and retain all key records. A subsequent DELETE retries all keys and finishes cleanup. |
| Concurrent scope updates, upload and deletion | Serialize mutations for the same workspace. A reservation that loses the race to deletion never attempts PUT. If PUT has already begun, deletion waits for the workspace lock and includes the reservation in cleanup. |
| Duplicate filename or identical contents | Each successful upload has its own ID and storage key. |
| MinIO disabled or DB unavailable | Storage-dependent requests fail with a generic 503 when applicable. `GET /health` remains a process liveness check. |

## 9. Testing Strategy

- **Ordinary tests.** Cover request schema boundaries, PDF filename/type/signature/size checks, exact limit and limit-plus-one behavior, unknown multipart parts, oversized chunked bodies and misleading Content-Length. Assert rejected requests never call the adapter.
- **PostgreSQL tests.** Use real JWTs, two users and a fake adapter for failure injection. Cover the catalog, CRUD, owner-only list pagination, scope replacement without disturbing documents, isolated access including foreign deletion during cleanup, storage failure, failed final upload commit, retry after partial deletion and the two upload/delete orderings. Assert migration seeds, constraints and rollback consistency. Extend migration checks to cover M1 → M2 → M1 → M2 while preserving M1 rows, and retain the existing clean upgrade and Alembic model check.
- **MinIO integration.** Use a dedicated private test bucket and a disposable DB. Exercise API upload, compare actual MinIO bytes and persisted SHA-256 against a valid PDF fixture, verify an anonymous object request is denied, then delete the workspace and confirm the object and DB rows are gone. Use a `minio` marker on the real-store test alongside `postgres`. Update the documented PostgreSQL-only command to exclude `minio`. The default suite already excludes all `postgres` tests.
- **Manual check.** Start the two local services, create two accounts, and use the documented HTTP examples to create, upload and list as the owner, check 404 as the other user, and delete as the owner. Confirm MinIO persistence across a restart, with a probe PDF still present before deletion.

Setup and commands to run at implementation time:

```sh
# Repository root, after populating the local environment
docker compose config --quiet
docker compose up -d --wait postgres minio
docker compose exec -T postgres createdb -U finresearch finresearch_m2_test
# Bootstrap a dedicated private test bucket per backend/README.md.

# From backend/
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked alembic check
uv run --locked pytest
uv run --locked pytest -m 'postgres and not minio'
uv run --locked pytest -m 'postgres and minio'
uv run --locked ruff check .
uv run --locked ruff format --check .
```

Set `TEST_DATABASE_URL` to the disposable asyncpg database ending in `_test` before the marked tests, and configure `TEST_STORAGE_BUCKET`, `TEST_STORAGE_ENDPOINT_URL`, `TEST_STORAGE_ACCESS_KEY_ID` and `TEST_STORAGE_SECRET_ACCESS_KEY` for the MinIO suite. Require a dedicated test bucket ending in `-test`. Run `git diff --check` and `git check-ignore .env` from the root. The backend currently has no separate type-check or build command.

## 10. Acceptance Criteria

- [x] **AC-01 (FR-01, FR-03)** Authenticated users receive the seeded catalog and supported years. Missing, invalid, expired or deleted-user credentials return 401 on valid M2 requests.
- [x] **AC-02 (FR-02, FR-03)** The owner can create, list, read and patch a workspace. The database contains exactly the expected company/year pairs. A second user cannot list, read, patch, delete, upload to or list documents for that workspace.
- [x] **AC-03 (FR-04, FR-05, NFR-01)** An owner upload returns 201 and appears in the correct list with sanitized metadata. PostgreSQL records the exact byte count and digest, and the private bucket contains the exact bytes. Rejected uploads leave neither metadata nor an object.
- [x] **AC-04 (FR-04, FR-05, FR-06, NFR-02)** Injected PUT, final commit and delete failures plus concurrent upload/delete tests demonstrate the specified visibility and retry behavior. After successful workspace deletion the objects, selection and document rows are gone.
- [x] **AC-05 (NFR-03)** Clean migrations and the M1-to-M2 round trip pass on PostgreSQL, Alembic reports no drift, and existing auth and health tests pass with no MinIO dependency.
- [x] **AC-06 (NFR-04)** Locked setup and documented private bucket bootstrap succeed. MinIO binds to loopback, survives restart with its volume, denies anonymous reads and passes the marked integration test. Ruff, format and Git whitespace checks pass, and `.env` is ignored.

## 11. Constraints

Use the existing modular FastAPI monolith and PostgreSQL as the relational authority. Follow AGENTS.md §§3, 7–12 and the M2 milestone boundary. Use Alembic and the backend uv project. Keep backward compatibility for M1 routes and token/cookie behavior. Use local infrastructure and test data for verification.

## 12. Assumptions and Risks

- The proposed MVP accepts PDF-only uploads up to 10 MiB, permits repeat uploads with separate IDs, and treats uploaded files as workspace-wide rather than company/year-scoped. The project guide leaves these details open.
- A reconfigurable workspace can change its company/year selections at any time in M2. Revisit that behavior when M3 adds in-flight ingestion and indexes.
- PostgreSQL and MinIO cannot share a transaction. Durable reservations and the deletion marker support retries. Timeouts and process termination can leave uncertain storage outcomes, so reconciliation requires checking the private bucket against PostgreSQL after in-flight requests drain.
- The exact MinIO image and dependency versions require validation during implementation, including pull availability, native arm64 support and SDK compatibility. No production object-storage deployment is required for M2.

## 13. Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-11-29
- Requirements Passed: 10/10
- Acceptance Criteria Passed: 6/6
- Tests Passed: 42/42 in the checked-in suite
- Blocking Issues: 0

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | The PostgreSQL API tests confirmed the seeded catalog and fiscal years. JWT tests and inspection of the existing-user dependency confirmed authentication and missing-subject handling. |
| AC-02 | PASS | PostgreSQL API tests confirmed CRUD, exact selections, cross-user denial, and empty pages for offsets at and beyond the signed 64-bit maximum. Create and PATCH returned a sanitized 422 for NUL names and left persisted data intact. |
| AC-03 | PASS | Bounded upload, sanitized metadata, exact bytes, SHA-256, and private bucket access passed. An oversized offset returns an empty document page for an active workspace owned by the caller, with 404 for foreign, missing, and pending-deletion workspaces. |
| AC-04 | PASS | Injected PUT, upload commit, and partial delete failures passed. Both upload/delete orderings passed. The real-store and live HTTP checks confirmed removal of originals and database metadata after successful cleanup. |
| AC-05 | PASS | Fresh online migration, Alembic drift check, the M1 → M2 → M1 → M2 round trip, and M1 health and auth regressions passed. Default Compose configuration listed only PostgreSQL. |
| AC-06 | PASS | Native ARM64 Compose build and readiness checks passed. MinIO published on loopback and private bucket bootstrap succeeded twice. Anonymous reads were denied and the same PDF bytes remained available after restart. Locked setup, lint, formatting, whitespace and environment-ignore checks passed. |

### Validation Results

| Check | Command or procedure | Result |
|---|---|---|
| Locked dependencies | `uv sync --locked` | PASS |
| Online migrations | `uv run --locked alembic upgrade head` and `uv run --locked alembic check` on a fresh disposable PostgreSQL database | PASS |
| Default suite | `uv run --locked pytest` | PASS, 31 tests |
| PostgreSQL suite | `uv run --locked pytest -m 'postgres and not minio'` | PASS, 10 tests |
| MinIO suite | `uv run --locked pytest -m 'postgres and minio'` | PASS, 1 test |
| API boundary probes | PostgreSQL regression tests `test_pagination_offset_boundaries` and `test_workspace_name_rejects_nul_without_mutations` | PASS, both list routes handle the overflow boundary and create and PATCH return 422 for NUL names |
| Local infrastructure | `docker compose config --quiet`, `docker compose build minio`, `docker compose up -d --wait postgres minio`, repeated private bucket bootstrap, and port and architecture checks with the isolated verification project | PASS |
| Live HTTP | Uvicorn served two test users. The check uploaded a PDF, restarted MinIO, compared exact bytes, confirmed foreign listing returned 404, and deleted the workspace and original. | PASS |
| Lint and format | `uv run --locked ruff check .` and `uv run --locked ruff format --check .` | PASS |
| Git and shell checks | `git diff --check`, whitespace checks for untracked files, `git check-ignore .env`, and `sh -n infra/minio/bootstrap.sh` | PASS |

### Resolved Findings

| Issue | Previous behavior | Re-verification |
|---|---|---|
| M2-V01 | Both list routes returned 500 for offset `9223372036854775808`. | Both return an empty page for authorized requests. The document route checks the active workspace before returning the page. Invalid offsets still return 422. |
| M2-V02 | PATCH returned 500 for a NUL character in the name. | The shared workspace name validator rejects NUL on create and PATCH before persistence. Both return a sanitized 422. |

### Verification Limitations

Verification used disposable local PostgreSQL and MinIO services on ARM64.
The existing Starlette TestClient deprecation warning appeared in all three
Pytest selections.

### Final Verdict

Both findings are resolved. All six acceptance criteria pass, including the
re-run of the live two-user HTTP check with a MinIO restart.
