# M1 — Backend Foundation and Authentication

## Metadata

- Task: m1_backend_foundation_authentication
- Status: COMPLETED
- Created: 2026-11-29
- Dependencies: Python 3.12, uv, Docker Compose and a local PostgreSQL instance for integration verification

## 1. Objective

Deliver the M1 exit gate: a reproducible FastAPI backend with a working health check, PostgreSQL migrations, registration and authenticated sessions, backed by tests and documented local configuration. Implement incrementally in roadmap order; this specification does not authorize implementation of subsequent steps by itself.

## 2. Current State

The repository is initialized with Git. `backend/pyproject.toml` defines Python 3.12, FastAPI, Uvicorn, Pytest, HTTPX and Ruff; `backend/uv.lock` exists. `backend/app/main.py` includes the router in `backend/app/api/health.py`, which returns `{"status":"ok"}` using `backend/app/schemas/health.py`. `backend/tests/test_health.py` covers the response and OpenAPI schema. `backend/README.md` documents backend setup and checks; the root `README.md` is empty. The root `.gitignore` excludes `.env` files and permits examples. No root `.env.example`, Compose file, database layer, migrations or authentication implementation was found. Existing test execution and database connectivity have not been verified as part of this specification.

## 3. Scope

### In Scope

- Preserve and verify the existing health endpoint and backend tooling; complete minimal setup documentation and example configuration.
- Add local PostgreSQL, validated settings, asynchronous database access and Alembic migrations.
- Add registration, login, access-token validation, current-user lookup, refresh rotation and logout, with tests and documentation.

### Out of Scope

Workspace and document management, ingestion, Redis, ChromaDB, LangGraph, frontend, OAuth login, deployment infrastructure and later milestones. Do not replace the existing root project or source files without approval.

## 4. Requirements

### Functional Requirements

- FR-01: `GET /health` returns HTTP 200 and `{"status":"ok"}` without requiring a database connection.
- FR-02: Local Compose provides only PostgreSQL, with persistent storage, a health check and a localhost-bound host port; configuration is supplied through documented environment variables.
- FR-03: Validated settings configure database connectivity and authentication; an async SQLAlchemy session dependency creates request-scoped sessions and disposes the engine on application shutdown. Verify a real PostgreSQL connection.
- FR-04: Alembic upgrades a clean PostgreSQL database to a `users` table with UUID primary key, unique normalized email, password hash and timezone-aware creation timestamp; migration downgrade and re-upgrade work.
- FR-05: `POST /api/v1/auth/register` validates email and password, normalizes email consistently, stores an Argon2id hash and returns a public user representation with HTTP 201. Duplicate normalized emails return HTTP 409, including concurrent registrations; invalid input returns 422.
- FR-06: `POST /api/v1/auth/login` accepts validated credentials, returns an access token and sets a refresh cookie on success; invalid credentials return 401 without revealing whether an account exists.
- FR-07: `GET /api/v1/auth/me` returns the authenticated public user; missing, malformed, invalid, expired or otherwise unacceptable bearer tokens return 401.
- FR-08: A migration adds `refresh_sessions` with UUID ID, user foreign key, unique token hash, family identifier, expiry, revocation and creation timestamps. A refresh atomically invalidates the presented token and issues a replacement and access token; expired, revoked, invalid and reused tokens are rejected. Reuse revokes the affected family, including any replacement, and concurrent use cannot produce multiple valid replacements.
- FR-09: `POST /api/v1/auth/logout` revokes the presented refresh session and clears its cookie; repeated logout is safe. A revoked token cannot refresh.
- FR-10: Document installation, environment setup, migration, startup, test and lint commands, authentication contracts, cookie behavior and local versus production configuration.

### Non-Functional Requirements

- NFR-01: Store neither plaintext passwords nor plaintext refresh tokens; never expose hashes or signing secrets in API responses, logs, example configuration or committed files.
- NFR-02: Access JWTs have a 15-minute lifetime and validate an explicitly configured algorithm, signature, expiry, issuer and audience. Refresh tokens are cryptographically random opaque values with a seven-day lifetime; only their hashes are persisted.
- NFR-03: Refresh cookies are HttpOnly, Secure in production and SameSite-configured; explicitly document local HTTP behavior and implement CSRF protection for cookie-authenticated refresh and logout. Reject unsafe cross-origin requests under the documented policy.
- NFR-04: Pin compatible dependencies through `backend/uv.lock`, use Python 3.12, typed interfaces, parameterized database operations and migrations rather than `create_all()` for schema deployment.
- NFR-05: Database failures yield a controlled server error without leaking credentials or internals; sessions roll back on failure and release resources. Test against PostgreSQL, not a substitute, for transactional and constraint behavior.
- NFR-06: The existing health tests and new unit and integration tests pass, alongside Ruff lint and format checks, using documented commands. Secrets remain untracked.

## 5. Technical Design

Keep the existing FastAPI app and health router. Add thin versioned auth routes using Pydantic request and response models, a service for authentication and persistence, and a database session dependency. The trusted bearer-token dependency validates the JWT and resolves its user; routes do not return ORM password or token fields.

Use PostgreSQL with SQLAlchemy 2.x async and asyncpg. Manage engine lifecycle at application startup/shutdown and sessions per request. Use async-compatible Alembic configuration and two ordered revisions: users, then refresh sessions. Enforce normalized-email uniqueness in the database, catching integrity conflicts after rollback rather than relying only on a preliminary lookup. Refresh tokens use a secure random generator and a one-way hash; execute rotation and replay handling transactionally with row locking or equivalent serialization. Retain revoked family records long enough to detect reuse. A database error must not be mistaken for invalid credentials.

Proposed public contracts: register takes email and password and returns `id`, `email`, `created_at`; login takes email and password and returns `access_token` and `token_type: "bearer"` plus a refresh cookie; refresh returns the same token response and rotates the cookie; logout clears the cookie; `/me` returns the public user. Use consistent JSON errors, 401 for authentication failures, 409 for duplicate email and 422 for validation. Select and document concrete password length bounds, email normalization, cookie name/path, CSRF origin policy and error schema before implementation; apply the same normalization on registration and login. JWT signing key, issuer, audience, allowed origins and database URL must be validated configuration, with no real secrets in examples. Restrict cookie scope to the auth endpoints where practical. No access token appears in a URL.

## 6. File-Level Changes

Paths below are proposed; existing files are identified explicitly. Additional small modules or migration revision filenames may be chosen to match implementation needs.

| File Path | Action | Description |
|-----------|--------|-------------|
| `README.md` (existing) | MODIFY | Project overview and local setup entry point. |
| `backend/README.md` (existing) | MODIFY | Database, migrations, auth, security and verification instructions. |
| `.env.example` | CREATE | Document non-secret settings and placeholders. |
| `docker-compose.yml` | CREATE | PostgreSQL service, persistent volume and health check. |
| `backend/pyproject.toml`, `backend/uv.lock` (existing) | MODIFY | Add compatible database, migration, settings, security and test dependencies. |
| `backend/app/main.py` (existing) | MODIFY | Register auth router and manage database lifecycle. |
| `backend/app/core/`, `backend/app/db/`, `backend/app/models/`, `backend/app/services/` | CREATE | Settings, security, async sessions, models and auth service modules as needed. |
| `backend/app/api/`, `backend/app/schemas/` (existing directories) | MODIFY | Add versioned auth routes, dependencies and typed request/response schemas. |
| `backend/alembic.ini`, `backend/alembic/` | CREATE | Async-compatible migration configuration and revisions. |
| `backend/tests/` (existing directory) | MODIFY | Add security, API and PostgreSQL integration tests; retain health tests. |

## 7. Implementation Plan

- [x] Step 1: Inspect existing work and verify health/tooling; complete missing minimal setup documentation without replacing existing files.
- [x] Step 2: When the subsequent step is requested, add PostgreSQL Compose service and validated settings; verify health and persistence.
- [x] Step 3: Add async engine/session lifecycle and verify an actual database query and cleanup.
- [x] Step 4: Add user model and first Alembic revision; verify clean upgrade, uniqueness, downgrade and re-upgrade.
- [x] Step 5: Add registration, validation and Argon2id hashing; test normalized duplicates and invalid inputs.
- [x] Step 6: Add login, signed access JWTs and `/me`; test token validation and credential failures.
- [x] Step 7: Add refresh-session migration, atomic rotation, replay handling, cookie/CSRF policy and logout; test concurrent rotation and revocation.
- [x] Step 8: Update setup/security documentation and lockfile; run the full required checks and record results.

## 8. Edge Cases and Failure Handling

Normalize equivalent email inputs consistently and enforce uniqueness under concurrent registration. Handle empty or malformed input, incorrect passwords, unknown users, invalid signatures and JWT claims, expired tokens and deleted users without exposing secrets. Serialize concurrent refresh attempts and revoke the family on replay, including a previously issued replacement. Reject expired or revoked refresh tokens, missing cookies and disallowed cross-origin requests; clear cookies consistently on logout. Roll back failed transactions and report database unavailability as a controlled error. Document recovery when PostgreSQL is unavailable and avoid claiming health checks database readiness.

## 9. Testing Strategy

From `backend/`, after dependencies and the test database are configured:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked alembic upgrade head
```

Use a dedicated disposable PostgreSQL test database; document exact environment variables and the command to create or select it before running integration tests. Verify migrations from an empty database, downgrade and re-upgrade, constraints, connectivity, transaction rollback, registration races, authentication failures, expired and invalid JWT claims, refresh rotation, expiration, replay, concurrent refresh, logout, cookie flags and CSRF rejection. Unit-test normalization, password hashing and token helpers. Retain the existing health/OpenAPI regression tests. Manually start Compose and the API, request `/health`, and exercise register/login/me/refresh/logout; verify volume persistence and secret exclusion with `git status --short` and `git check-ignore .env`. No type checker or build command is currently configured; add and document one only if introduced. Tests must not depend on external APIs or production data.

## 10. Acceptance Criteria

- [x] AC-01: Existing health response and schema tests pass without PostgreSQL; manual `/health` returns the specified body. (FR-01, NFR-06)
- [x] AC-02: Compose starts only PostgreSQL, reports healthy, persists data across restart and binds its host port to localhost; documented settings connect and a real async query succeeds with proper cleanup. (FR-02, FR-03)
- [x] AC-03: Clean migration upgrade, downgrade and re-upgrade succeed on PostgreSQL; users and refresh sessions have the specified constraints, types and relationships. (FR-04, FR-08, NFR-04)
- [x] AC-04: Registration tests establish input validation, Argon2id storage, public responses and normalized duplicate rejection including a concurrent race. (FR-05, NFR-01)
- [x] AC-05: Login and `/me` tests cover valid credentials and missing, malformed, expired, incorrectly signed, wrong issuer/audience and invalid tokens; failures reveal no account existence. (FR-06, FR-07, NFR-02)
- [x] AC-06: PostgreSQL integration tests prove rotation, expiry, revocation, replay family revocation and concurrent refresh behavior; logout clears the cookie and prevents refresh. (FR-08, FR-09, NFR-02)
- [x] AC-07: Cookie flag and cross-origin tests verify the documented CSRF policy and production/local configuration. (NFR-03)
- [x] AC-08: Failure tests verify rollback, resource release and controlled errors without credential or internal disclosure. (NFR-01, NFR-05)
- [x] AC-09: Documentation provides reproducible commands, contracts, configuration and security behavior; `.env` is ignored, examples contain no real secrets, lockfile is current, and all documented tests and Ruff checks pass. (FR-10, NFR-01, NFR-04, NFR-06)

## 11. Constraints

Follow `AGENTS.md` roadmap ordering and its immediate instruction to begin only with steps 1–2; subsequent implementation requires the appropriate subsequent request. Do not overwrite existing work without approval. Use a modular monolith, PostgreSQL, Python 3.12 and uv; no paid service or extra infrastructure. Preserve the existing `/health` contract. JWT and cookie protection must not depend on tokens in URLs. Keep credentials and hashes private, and document local-only security trade-offs.

## 12. Assumptions and Risks

This document plans the whole M1 because the user requested a milestone specification; it is not a request to implement the milestone. Existing code and lockfile have not been validated by running tests here. Exact compatible dependency versions, password policy, CSRF mechanism and production origin configuration remain implementation decisions and must be documented and tested. Refresh replay detection trades availability for security: a concurrent reuse revokes the family, so clients must coordinate refresh requests. PostgreSQL and Docker availability are prerequisites for integration verification. The root and backend both contain Python project metadata; preserve both until their intended relationship is explicitly resolved.

## 13. Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-11-29
- Requirements Passed: 16/16
- Acceptance Criteria Passed: 9/9
- Tests Passed: 7/7
- Blocking Issues: 0

### Acceptance Criteria Results

| ID | Status | Evidence |
|---|---|---|
| AC-01 | PASS | Health response, OpenAPI and connection-refusal tests. Uvicorn HTTP smoke returned the specified body. |
| AC-02 | PASS | Isolated Compose service became healthy, published on 127.0.0.1:5432 and preserved a probe record across restart. PostgreSQL test executed an async SELECT 1. |
| AC-03 | PASS | Alembic upgraded, downgraded and re-upgraded the test database. Alembic check found no schema drift. |
| AC-04 | PASS | PostgreSQL registration race returned one 201 and one 409. Tests checked normalization, password bounds, Argon2id, public fields and redaction. |
| AC-05 | PASS | Tests covered valid login and bearer lookup, generic credential errors, invalid JWT claims, signature, expiry and unknown user IDs. |
| AC-06 | PASS | Tests covered expiry, rotation, concurrent presentation, persisted family revocation and logout. Uvicorn smoke confirmed logout and revoked-cookie rejection. |
| AC-07 | PASS | Tests checked local and production cookie flags and origin rejection for refresh and logout. |
| AC-08 | PASS | Connection refusal produced a redacted 503 while liveness remained available. The database test exercised duplicate-insert rollback and subsequent successful login. Lifespan and session context managers handled cleanup. |
| AC-09 | PASS | Setup and auth walkthrough documented. Locked sync, tests, Ruff, Git diff check and environment ignore check passed. |

### Validation Results

| Check | Command | Result |
|---|---|---|
| Locked dependencies | `uv --directory backend sync --locked` | PASS |
| Full suite | `uv --directory backend run --locked pytest -m ''` with disposable `TEST_DATABASE_URL` | PASS, 7 tests |
| Lint and format | `uv --directory backend run --locked ruff check .` and `uv --directory backend run --locked ruff format --check .` | PASS |
| PostgreSQL persistence | Compose `restart postgres`, `up -d --wait postgres`, probe SELECT and `port postgres 5432` | PASS |
| HTTP smoke | Temporary Uvicorn process and localhost HTTP client | PASS |
| Git checks | `git diff --check` and `git check-ignore .env` | PASS |

### Issues Found

No blocking defects were found. The existing Starlette TestClient integration emits a deprecation warning about its HTTPX backend.

### Verification Limitations

Verification used local PostgreSQL and HTTP. Production cookie flags were verified using HTTPS request URLs in the API test client. Production deployment is outside M1.

### Final Verdict

M1 meets the local backend foundation and authentication exit gate.
