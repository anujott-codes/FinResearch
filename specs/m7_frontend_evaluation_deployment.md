# M7 — Frontend, evaluation and deployment

## Metadata

- Task: m7_frontend_evaluation_deployment
- Status: BLOCKED
- Created: 2026-12-06
- Dependencies: Completed M1–M6, Docker Compose for local verification, and AWS, DNS, SEC and model provider access for the live demonstration.

## 1. Objective

Deliver a browser workflow for researching Apple and Microsoft FY2022–2024 filings, from account creation and ingestion through cited answers and saved comparative reports. Ship a reproducible local demo, automated checks and a verified single-instance AWS deployment over HTTPS. Capture evidence that a reviewer can reproduce from the release instructions.

## 2. Current State

- The repository has no frontend, GitHub Actions workflow, application Dockerfiles or production deployment configuration. [docker-compose.yml](../docker-compose.yml) starts PostgreSQL with optional Redis, Chroma and MinIO. [backend/README.md](../backend/README.md) documents host-run API, worker and recovery commands.
- [Auth routes](../backend/app/api/auth.py) issue a bearer access token and rotate the HttpOnly `finresearch_refresh` cookie scoped to `/api/v1/auth`. Refresh and logout require an allowed Origin. Production sets Secure on the cookie. [Workspace routes](../backend/app/api/workspaces.py), [document routes](../backend/app/api/documents.py) and [ingestion routes](../backend/app/api/ingestion.py) already provide the catalog, owner-only CRUD, multipart PDF upload, document listing, ingestion admission and per-job status.
- [Query routes](../backend/app/api/retrieval.py) distinguish JSON research from document Q&A. [Research routes](../backend/app/api/research.py) support comparative admission, durable status, bearer SSE and retrieval by report ID. There is no workspace run or report listing. [read_saved](../backend/app/services/reports.py) checks current selection and published chunk eligibility in addition to ownership. [Research schemas](../backend/app/schemas/research.py) expose decimal strings, validated comparison cells, chart series, citations and gaps.
- [StorageSettings](../backend/app/core/config.py) and [S3Storage](../backend/app/services/storage.py) currently require an explicit endpoint and key pair for S3-compatible storage. AWS deployment needs an instance-role mode while preserving MinIO behavior.
- [ADR 0004](../docs/adr/0004-background-research-and-streaming.md) describes stream and worker recovery. [M4 retrieval evidence](../docs/m4_retrieval_evaluation.md) and [M6 performance evidence](../docs/m6_performance.md) record existing measurements. The backend already has PostgreSQL auth, workspace, retrieval, research, worker and streaming integration tests.

## 3. Scope

### In Scope

Next.js App Router with TypeScript and Tailwind CSS, workspace and document management, research and reports, a workspace-scoped history endpoint, deployment-specific storage configuration, containers and GitHub Actions, a one-EC2 HTTPS demo with private S3, and reproducible evaluation and operations documentation.

### Out of Scope

New companies or years, conversation persistence across independent questions, report export or sharing, private document downloads, advanced PDF processing, agent redesign, event replay, multi-instance deployment, managed databases, and automatic production deployment on push.

## 4. Requirements

### Functional Requirements

- FR-01 — Register, sign in, restore an authenticated session after reload and sign out using the existing auth routes. Protected deep links return to the intended page after authentication.
- FR-02 — List, create, edit and delete owned workspaces. Use the API catalog for ticker and year options. Show scope, readiness, validation feedback and a pending deletion or ingestion conflict. Confirm deletion in the UI.
- FR-03 — List SEC filings and PDFs with source metadata and ingestion state. Upload one PDF up to 10 MiB. Provide explicit SEC ingestion and separately selected private PDF ingestion, with a disclosure before a PDF is sent for hosted processing. Show job states, failures and available retry actions.
- FR-04 — Support exact facts and calculations, cited filing questions and comparative reports. Render clarification, partial results and missing evidence. Stream document Q&A when configured and present its validated final result.
- FR-05 — Follow comparative run progress, resume the same run after reload or disconnect and open completed reports. List durable runs and discover saved reports from the workspace. Bind one idempotency key to each comparative submission attempt and reuse it when recovering a lost response.
- FR-06 — Render saved reports with comparison tables, charts, evidence excerpts, provenance links and gaps. A chart and its accessible table must reflect the same validated values and units.
- FR-07 — Provide a documented clean-checkout local demo with deterministic CI inputs and a real-data mode. Run backend checks, frontend checks, a production build and browser integration tests in GitHub Actions.
- FR-08 — Release and verify a Docker Compose deployment on one EC2 instance with Nginx, HTTPS, private S3, health checks, persistent data and a recovery runbook.
- FR-09 — Publish repeatable evaluation results, a linked architecture diagram and a short demo recording that follows the released workflow. Tie numeric claims to the measured release and workload.

### Non-Functional Requirements

- NFR-01 — Keep access tokens in memory, leave refresh cookies under backend control and keep browser requests same-origin. Clear protected state across sign-out and account changes. The API must enforce workspace, run, evidence and report authorization.
- NFR-02 — Render untrusted names, excerpts and answers as text. Link only to validated HTTPS SEC sources or authorized in-app evidence views. Keep tokens, private content and secrets out of environment templates, image layers, URLs, logs and retained CI evidence.
- NFR-03 — Support keyboard navigation, visible focus, labeled controls and accessible status updates. At 375px and 1280px viewport widths, core controls must remain usable and wide tables must scroll within their own region.
- NFR-04 — Bound polling and reconnection. Stop work on navigation or terminal state and surface actionable 401, 404, 409, 413, 422, 429, and dependency/transient failure messages without exposing raw exceptions. Continue to use durable status when report SSE is unavailable.
- NFR-05 — Use locked, compatible dependencies, small worker concurrency and opt-in live provider tests. Preserve existing API contracts and local MinIO operation. Keep data services private in the cloud and verify the release can be restarted and restored.

## 5. Technical Design

### Browser and API

Use public sign-in and registration routes, a workspace list, a workspace page with documents, research and history views, and stable run/report deep links. Use a client auth provider and a typed fetch layer with relative `/api/v1` URLs. Use current FastAPI OpenAPI output where it captures the contract and checked TypeScript types for SSE frames. Keep protected data in client state, separate by authenticated user and workspace, and clear it on logout or account switch. Render loading, empty, pending and error states explicitly.

Bootstrap through `POST /auth/refresh` and `GET /auth/me`. Serialize same-tab refreshes and use an origin-wide browser lock for cookie-changing operations in supported browsers, with a cross-tab session-change notification that contains no token. Test simultaneous tab bootstrap and expiry against actual refresh rotation. For supported browsers use a current secure-context release with Web Locks and BroadcastChannel. Retry a bearer request once after an explicit authentication rejection. Treat a transient refresh outage as recoverable. Resolve responses from older auth or workspace state by cancellation or request identity. Validate return paths as internal routes. Report a failed server logout as unconfirmed locally and allow retry.

| User action | Existing browser contract under `/api/v1` |
|---|---|
| Select or edit scope | `GET /companies` plus `/workspaces` CRUD. Use the backend's limit/offset for lists. |
| Upload and ingest | `POST /workspaces/{id}/documents` with exactly one multipart `file`. List documents with GET. Use `POST /workspaces/{id}/ingest` with `include_sec` and explicit `document_ids` as applicable. Poll returned IDs at `GET /jobs/{id}` and refresh workspace and documents on completion. |
| Financial or research query | `POST /workspaces/{id}/query` with `workflow: "research"` and JSON response. Render the financial, qualitative or clarification variant. |
| Document Q&A | Same POST without `workflow`, requesting `text/event-stream`. Handle named `progress`, `result` and `error` events. The JSON answer remains available without stream negotiation. |
| Comparative report | `POST /workspaces/{id}/research` with `Idempotency-Key`. Store the accepted run in the route. Recover by `GET /research/{run_id}` and observe `GET /research/{run_id}/events`. On completion load `GET /reports/{report_id}`. |
| Q&A evidence detail | `GET /workspaces/{id}/evidence/{evidence_id}` through the authenticated client. Render saved research citations from the authorized report payload, including filing date/period for facts and section/anchor for excerpts when supplied. |

Decode bearer SSE through streaming fetch with an abort signal. Handle chunk boundaries, UTF-8 splits, comments and multiple frames. Treat report progress as advisory. On stream error or close, read durable status and use bounded polling with backoff while active. Reopen streams with a valid token when appropriate. Use the reported generation to avoid progress regression from stale events. Stop on completion, failure, sign-out or route exit. An interrupted Q&A stream has no durable run to reconnect to, so offer a deliberate retry if there was no final result. Only recover an ambiguous comparative submission with its original body and idempotency key.

Build chart points by joining `chart_series` to `targets` by target ID. Group by metric and unit, order by fiscal year and represent missing points as gaps. Use decimal strings for exact display and evidence, and convert only finite values for plotting. Use an accessible results table for the full precision, units and gaps. Sanitize link destinations before rendering and keep private filenames and page locators in the UI.

### Durable history

Add `GET /api/v1/workspaces/{workspace_id}/research?view=all|reports&limit=20&offset=0` with `view=all` by default, limit from 1 to 100 and existing offset validation conventions. Return `{items: RunStatus[], has_more: boolean}` in descending creation time with run UUID as a tie-breaker. Use owner authorization, exclude workspaces being deleted, and reuse the saved-report visibility predicate for completed entries. The reports view contains only currently visible completed runs. Apply eligibility before pagination and compute `has_more` using one additional eligible row. A completed item that fails report visibility is absent from both views. Preserve the existing status and detail API behavior. Omit question text, report body, citations and counts of hidden rows from the summary. Use existing tables and store no duplicate history. Compare the query plan with existing indexes before proposing a migration.

### Deployment

- Build the frontend with Next.js standalone output and include generated static assets. Use the same locked backend image for FastAPI, Alembic, both Celery queues and the reconcilers. Start at one worker slot per queue and measure system headroom. Retain existing local Compose profiles and add an explicit browser demo configuration.
- Use Nginx as the single browser origin in local full-stack verification and production. Proxy `/api/v1/` and `/health` to FastAPI and application pages to Next.js. Preserve auth headers, Origin, status codes and Set-Cookie. Configure an API request ceiling of 11 MiB so the backend can enforce its file and multipart limits. Disable response buffering, compression and caching on both SSE routes and set the upstream idle timeout above the longest quiet server interval. Replace incoming forwarding headers and trust only the configured immediate Nginx peer in Uvicorn. Set the exact public origin in `AUTH_ALLOWED_ORIGINS`. [Next.js standalone output](https://nextjs.org/docs/app/api-reference/config/next-config-js/output), [Nginx proxy settings](https://nginx.org/en/docs/http/ngx_http_proxy_module.html), [Nginx request body settings](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_max_body_size).
- Use a production Compose definition with Nginx, frontend, API, ingestion and research workers, a supervised research reconciler and scheduled one-shot ingestion reconciliation. Use a persistent PostgreSQL volume, Redis broker/control with persistence and no eviction, a separate evictable cache, and persistent Chroma. Publish only the Nginx web ports. Restrict administrative access and document certificate issuance, renewal and reload. Apply Alembic once per release before starting the new application services. Verify dependency connectivity independently of the shallow `/health` route.
- Keep the explicit local endpoint and credential pair for MinIO. Add explicit AWS storage mode with regional SDK resolution and the default credential chain, so Boto3 uses the EC2 instance profile in production. Require IMDSv2 and verify role access from the API and worker containers. Keep access scoped to the application's bucket and needed object operations. Enable S3 Block Public Access and default encryption. Use a documented backup and retention policy that accounts for original-document recovery and deletion semantics. [Boto3 credentials](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html), [EC2 metadata configuration](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-service.html), [S3 Block Public Access](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html), [S3 default encryption](https://docs.aws.amazon.com/AmazonS3/latest/userguide/default-bucket-encryption.html).
- Record the deployed commit or image digest, migration revision and previous release. Run an encrypted backup and a restore rehearsal against an isolated database. Verify a restored report and retained original, and document how to rebuild Chroma through the M3 recovery procedure. Keep the production env file outside version control and inject only settings each process needs. Require confirmation of AWS access, intended spending and provider credentials before provisioning. The reference demo uses public SEC documents and a synthetic PDF for the upload test, with private hosted settings off by default.

## 6. File-Level Changes

| File Path | Action | Description |
|---|---|---|
| `frontend/package.json`, `frontend/package-lock.json`, `frontend/next.config.ts`, `frontend/src/` | CREATE | App Router, locked tooling, typed API, auth, workspace, research and report views. |
| `frontend/playwright.config.ts`, `frontend/tests/` | CREATE | Browser tests and targeted frontend tests. |
| `backend/app/api/research.py`, `backend/app/schemas/research.py`, `backend/app/services/reports.py` | MODIFY | Add workspace history and share saved-report eligibility. |
| `backend/app/core/config.py`, `backend/app/services/storage.py` | MODIFY | Add AWS credential-chain mode and preserve MinIO configuration. |
| `backend/tests/test_m7_history.py`, `backend/tests/test_m7_storage_config.py`, `backend/tests/m7_demo.py` | CREATE | Authorization tests, storage configuration tests and an isolated deterministic demo entry point. |
| `frontend/Dockerfile`, `backend/Dockerfile`, `frontend/.dockerignore`, `backend/.dockerignore` | CREATE | Reproducible builds with scoped contexts. |
| `compose.demo.yml`, `compose.production.yml`, `infra/nginx/`, `.github/workflows/ci.yml` | CREATE | Browser demo overlay, cloud stack, reverse proxy and CI. |
| `.env.example`, `.gitignore`, `README.md`, `backend/README.md` | MODIFY | Local example settings, generated-file ignores, demo entry point and operations references. |
| `docs/architecture.md`, `docs/adr/0005-web-and-single-instance-deployment.md`, `docs/m7_deployment.md`, `docs/m7_evaluation.md` | CREATE | Architecture diagram, decisions, runbook and measured release evidence. |
| `AGENTS.md` | MODIFY | Record agreed architecture changes and update milestone status after verification. |

## 7. Implementation Plan

- [x] Step 1 — Implement and test history visibility and AWS storage configuration against existing backend behavior.
- [x] Step 2 — Scaffold Next.js and add the browser auth client, private routes, workspace CRUD, PDF upload and ingestion.
- [x] Step 3 — Integrate JSON queries, cited Q&A, comparative run submission and reconnect, history and report rendering.
- [x] Step 4 — Build the application images, route the local browser demo through Nginx and wire deterministic fixtures into browser integration and CI.
- [ ] Step 5 — Prepare the production stack and runbook. After cloud prerequisites are available, deploy the verified revision, apply migration, validate TLS and access boundaries, and exercise restart and restore.
- [ ] Step 6 — Run the release benchmark and browser smoke, record the methodology and results, and capture the demo recording.

## 8. Edge Cases and Failure Handling

| Condition | Expected behavior |
|---|---|
| Expired token, simultaneous tabs or stale response | Serialize refresh, retry once on 401, and discard protected responses from prior authenticated state. |
| Scope changes or deletion during viewing | Refresh scoped lists, honor consistent 404 and clear unavailable protected content. |
| Upload rejected or outcome ambiguous | Show validation or storage feedback. Reload the document list before a manual retry after a lost response. |
| Provider, Redis or worker outage | Present backend availability or queued status as reported. Continue safe status reads and expose operator recovery in the runbook. |
| 429 or stream capacity exhausted | Honor `Retry-After` when supplied. Back off polling and retain the already admitted run. |
| Unsupported chart data, unavailable evidence or missing period | Show readable tables, evidence gaps and a scoped unavailable state. |
| Migration, disk capacity or health failure during deployment | Halt rollout and follow the documented compatible rollback or isolated restore procedure. Pause admissions before an incompatible restore. |

## 9. Testing Strategy

Run existing backend checks from the repository root.

```sh
uv --directory backend sync --locked
uv --directory backend run --locked pytest
uv --directory backend run --locked ruff check .
uv --directory backend run --locked ruff format --check .
uv --directory backend run --locked alembic upgrade head
uv --directory backend run --locked alembic check
uv --directory backend run --locked pytest -m 'postgres and not minio'
uv --directory backend run --locked pytest -m 'postgres and minio'
```

Run migration checks against disposable PostgreSQL. Provision `TEST_DATABASE_URL`, isolated Chroma and Redis, and the test MinIO bucket and credentials as documented in the existing backend README. Provision any additional fixture settings demanded by each marker. Make required CI jobs fail on missing prerequisites or unexpected skips. Backend regressions cover history ordering/pagination, cross-owner access, scope changes, invalidated publication, MinIO compatibility and mock SDK configuration in AWS mode.

Add these scripts and run them from `frontend/`.

```sh
npm ci
npm run lint
npm run typecheck
npm test
npm run build
npx playwright install --with-deps chromium
npm run test:e2e
```

Test SSE frame parsing, refresh coordination and chart/gap mapping. Run Chromium against a built app and real API behind Nginx with isolated infrastructure, existing SEC fixtures and deterministic provider adapters. Cover registration through logout and reload, two-user isolation, workspace validation and CRUD, valid/invalid uploads, ingestion and both query modes, report response loss and reconnect, citations and charts. Use a test-controlled pause to disconnect the browser before releasing a running job, then verify durable completion before reopening the browser route. Verify auth rotation with two tabs, stale response handling and an error state for inaccessible reports. Check keyboard and responsive behavior manually as well.

Use `docker compose -f docker-compose.yml -f compose.demo.yml config --quiet` and `docker compose -f compose.production.yml config --quiet` after supplying their documented test or deployment environment. Validate rendered Nginx configuration with `nginx -t` inside its service. For the deployed smoke run, validate certificate chain and redirect, secure refresh cookies, backend/worker connectivity, private ports and S3, SSE through Nginx, and end-to-end access with two accounts. Verify from the browser with the live SEC/model configuration and record any unavailable evidence.

For evaluation, pin the commit, fixture/corpus, sample count, environment, provider mode, warm-up and cache state. Reuse the documented M4 evaluation and M6 measurement commands. Record retrieval Recall@K and MRR, expected fact and citation checks for the roadmap examples, P50/P95 reads and queue-to-completion times with pass/failure counts. Publish fixture and deployed measurements with their own labels and evidence. Record model cost only where actual usage and pricing inputs are available. Scrub artifacts and the recording of secrets and private data.

## 10. Acceptance Criteria

- [x] AC-01 (FR-01, NFR-01) — Browser registration/sign-in, authenticated reload, simultaneous tab refresh and logout pass. Reload after logout requires sign-in, and access tokens are absent from browser storage and URLs.
- [x] AC-02 (FR-02, FR-03, NFR-01, NFR-04) — Two users demonstrate isolated CRUD and document/job access. Valid PDF and SEC inputs work, invalid/oversized uploads show feedback, job failure remains visible, and private hosted ingestion requires explicit selection and server opt-in.
- [x] AC-03 (FR-04, NFR-02, NFR-04) — The four roadmap questions produce expected fixture outcomes and evidence. Tests also cover clarification, missing evidence, validated Q&A completion and interrupted streams.
- [x] AC-04 (FR-05, NFR-01, NFR-04) — Replaying one admission after a lost response yields one run and one report. Reload and SSE loss recover the same run. History survives reload, supports pagination and omits cross-owner, deleted or newly ineligible reports.
- [x] AC-05 (FR-06, NFR-02, NFR-03) — Every displayed report datum and citation resolves to its structured source. Missing years remain gaps, citation links follow the stated policy, and keyboard and viewport checks pass.
- [ ] AC-06 (FR-07, NFR-05) — A clean checkout runs the documented demo and GitHub Actions passes backend, frontend, production build and browser checks without paid API credentials.
- [ ] AC-07 (FR-08, NFR-01, NFR-05) — The recorded release passes HTTPS smoke, private service and S3 checks, explicit migration, process restart, and isolated restore validation. The runbook includes backup, recovery and rollback commands.
- [ ] AC-08 (FR-09) — A reviewer can reproduce the published measurements from recorded inputs and commands and can follow the linked diagram and demo recording for the verified release.

## 11. Constraints

Maintain the M1–M6 authorization, evidence and job reliability semantics and the fixed dataset. Keep cloud services limited to the agreed single-instance demo. Preserve local MinIO and existing API clients. Document changed architecture in an ADR. Use deterministic test providers only in the test/demo fixture entry point and keep that entry point outside the production runtime. Keep optional hosted private PDF settings off until deliberately enabled.

## 12. Assumptions and Risks

- The same-origin proxy, browser support baseline, durable history shape and manual release are proposed M7 defaults. Current local README origins and example configuration must account for the browser demo origin.
- AWS account access, approved spend, a public domain, DNS control, SEC contact details and billing-enabled model credentials are external prerequisites. Local and CI work can proceed while those are pending. The live verification gate stays open until the deployed workflow is exercised.
- EC2 size and region depend on observed memory, disk, provider access and expected demo load. Record sizing and costs from the actual deployment. Single-host failure requires the documented recovery procedure.
- Public release should use demo-safe data and document registration exposure and provider budgets. Ordinary hosted comparative planning and Q&A depend on enabled worker/API model settings.

## 13. Verification Report

### Summary

- Status: BLOCKED
- Verified On: 2026-12-06
- Requirements Passed: 10/14
- Acceptance Criteria Passed: 5/8
- Tests Passed: 161/161 checked-in tests run locally.
- Blocking Issues: Three release gates require external evidence. All four findings from the prior failed verification were addressed and verified locally.

### Requirement Results

| Status | Requirements | Evidence |
|---|---|---|
| PASS | FR-01 through FR-06, NFR-01 through NFR-04 | The backend and browser suites cover the signed-in workflow, workspace and document access, scoped citations, retry timing, report recovery, and report rendering. |
| BLOCKED | FR-07 through FR-09, NFR-05 | The local fixture workflow, standalone build, MinIO integration, production Compose environment checks and fixture measurement passed. Remote CI and the live release, restore, evaluation and recording still need evidence. |

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | Browser registration, concurrent tab refresh, reload and logout were rerun. Earlier explicit sign-in and token-storage checks remain applicable. The new browser cooldown test confirmed that an authenticated cooldown does not carry over to a different account. |
| AC-02 | PASS | The browser workflow exercised valid and invalid PDFs, SEC ingestion, hosted PDF selection and workspace scope edits. Backend tests covered upload limits, ingestion failures and owner isolation. The cleanup regression exercised failure before and after the deletion marker, reload, the pending list, retry and cross-owner isolation. |
| AC-03 | PASS | All roadmap questions passed. The filing Q&A browser assertion checked MSFT FY2024 and its supporting fixture text. JSON and SSE backend tests ranked an FY2023 distractor higher, checked scope before model context, and verified the missing-evidence response. The browser retried after an SSE response closed following a progress event. A separate browser test verified that a cooldown blocks requests before the deadline and leaves the filing quota usable. |
| AC-04 | PASS | The browser lost an admission response, received a 429 during recovery, then reused the original key after the cooldown. The run completed while the browser was disconnected. History showed one report and hid it after scope narrowing. PostgreSQL tests verified pagination and owner-only history. |
| AC-05 | PASS | The browser reopened the report and followed its citations. Values, gaps and table scrolling were exercised at 375px and 1280px, including returning focus to the citation trigger. |
| AC-06 | BLOCKED | The Docker fixture stack and local frontend/backend checks passed. A GitHub Actions run from a clean checkout of this revision is pending. |
| AC-07 | BLOCKED | Production Compose per-service environment allowlists and local Nginx config passed. HTTPS, S3 role access, private ports, restart and an isolated restore require a live EC2 release. |
| AC-08 | BLOCKED | The architecture and fixture methodology are documented and the fixture benchmark reran. Deployed measurements and the release recording are pending. |

### Validation Results

| Check | Command | Result |
|---|---|---|
| Backend suite, migration and fixture measurement | From `backend/`, `.venv/bin/pytest -q -o addopts='' --tb=short` against isolated PostgreSQL, Redis, Chroma and MinIO with `M6_MEASUREMENT_OUTPUT=/private/tmp/finresearch-m7-fix-measurement.json` | PASS. 153 tests, including Alembic upgrade, downgrade and drift checks, and the opt-in local fixture benchmark. One upstream telemetry deprecation warning. |
| Backend lint and formatting | `backend/.venv/bin/ruff check backend infra/check-production-env.py`, `backend/.venv/bin/ruff format --check backend infra/check-production-env.py` | PASS. |
| Frontend static and unit checks | `npm --prefix frontend run lint`, `npm --prefix frontend run typecheck`, `npm --prefix frontend test` | PASS. Five unit tests. |
| Local images and proxy | `docker compose --project-name finresearch-m7 --env-file .env.demo.example -f docker-compose.yml -f compose.demo.yml --profile ingestion --profile storage up -d --build --wait`, then `exec -T nginx nginx -t` with the same Compose flags | PASS. The standalone web image and fixture backend images built. The final frontend was rebuilt with `up -d --build --wait --no-deps web`. |
| Browser suite | `M7_BROWSER_CHANNEL=chrome M7_WORKER_CONTROL=1 npm --prefix frontend run test:e2e` | PASS. Three tests in 24.0s on the final rerun. |
| Production environment | `python3 infra/check-production-env.py` | PASS. Compose rendered with dummy settings and each service matched its expected environment keys. |
| Patch whitespace | `git diff --check` | PASS. |

### Issues Found

| ID | Prior severity | Related criterion | Location and resolution | Blocking |
|---|---|---|---|---|
| M7-V01 | HIGH | AC-03 | [Shared document Q&A](../backend/app/services/document_qa.py) scopes candidates before ranking. Backend and browser tests verified FY2024 evidence and the missing-evidence path. | NO |
| M7-V02 | MEDIUM | AC-02, AC-03 | [Admission guards](../frontend/src/components/session.tsx) enforce per-bucket retry deadlines. Browser tests blocked premature submissions and verified recovery with the original report key. | NO |
| M7-V03 | MEDIUM | AC-02 | [Workspace recovery](../frontend/src/components/workspaces.tsx) hides protected content during cleanup and exposes owner-only recovery after reload. Backend tests verified concurrent cleanup and metadata visibility. | NO |
| M7-V04 | MEDIUM | AC-07 | [Production Compose](../compose.production.yml) allowlists settings per service. The configuration check verified that Alembic and the reconciler receive no JWT or model credentials. Live deployment verification remains open. | NO |

No local blocking implementation defects were identified in the verified scope.

### Verification Limitations

Local verification used the existing isolated Docker project and installed Chrome. GitHub Actions for a committed M7 revision, AWS deployment credentials and DNS, live provider evidence, isolated restore and the release recording were unavailable. Fixture benchmark timings apply to the local deterministic workload.

### Final Verdict

The four remediation fixes passed local verification. M7 remains blocked on the remote CI run, the live deployment and restore checks, and the deployment measurements and recording. Complete those gates before marking M7 complete.
