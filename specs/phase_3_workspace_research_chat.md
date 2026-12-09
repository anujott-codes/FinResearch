# Phase 3 — Workspace research chat

- Status: COMPLETED

## Objective

Let an authenticated workspace owner submit natural-language research messages
and reopen the conversation from another browser session. Reuse the financial,
document Q&A, and comparative report pipelines.

## Implementation and acceptance

- FR-01. One conversation per workspace supports message submission and
  cursor-paginated history. A duplicate client UUID replays the original turn
  when the message matches. An owner cannot read or write another workspace's
  conversation.
- FR-02. The router resolves explicit scope, bounded recent context, and
  workspace selections. Run the four-turn Apple revenue, previous year, growth,
  and comparative risk scenario. Verify that growth cites both input years and
  the comparative report cites both companies. Ambiguous or unsupported
  requests require clarification.
- FR-03. Filing questions use the existing document Q&A service. Private PDFs
  require both hosted-processing flags. Historical answers stop exposing a
  deleted source or evidence outside the current workspace scope.
- FR-04. Persist turns and report references in PostgreSQL. Commit report
  admission and its turn together, then use the existing Celery delivery and
  retry paths. Verify that a broker outage leaves a recoverable turn and that
  history later returns the saved report, tables, charts, and citations.
- NFR-01. No new services or dependencies. Existing research and event routes
  retain their contracts. Run the default backend suite, focused integration
  tests, Alembic schema check, and Ruff.

See [ADR 0006](../docs/adr/0006-workspace-research-chat.md) for design and
[the backend guide](../backend/README.md#unified-workspace-chat) for API examples.

## Verification Report

### Summary

- Status: PASSED
- Verified On: 2026-12-09
- Requirements Passed: 5/5
- Acceptance Criteria Passed: 5/5
- Tests Passed: 184/184 across the two required pytest runs
- Blocking Issues: 0

### Acceptance Criteria Results

| ID | Status | Evidence |
|----|--------|----------|
| AC-01 (FR-01) | PASS | The chat API tests verified pagination, duplicate UUID replay and conflict, history after login, and cross-owner read and write isolation. The migration verifies database uniqueness and workspace ownership of run references. |
| AC-02 (FR-02) | PASS | The four-turn scenario retained both growth citation years and both companies in the risk report. Router and API regressions verified unsupported growth, unsupported companies in coordinated targets, and missing or ambiguous comparison referents. An explicit clarification reply retained the named peer and fiscal year. |
| AC-03 (FR-03) | PASS | API tests exercised SEC and private PDF retrieval, both private-hosting flags, evidence removal at the PDF deletion marker, and hiding financial answers after fiscal scope removal. |
| AC-04 (FR-04) | PASS | Admission commits the chat link and run in one transaction before publishing. The Redis/Celery regression recovered an unpublished run after a simulated broker outage and returned its saved report, comparison rows, chart series, and citations in the original turn. |
| AC-05 (NFR-01) | PASS | The implementation uses the existing PostgreSQL, Chroma, Redis, Celery, and model infrastructure. Legacy research, retrieval, history, and event tests passed. Alembic and Ruff checks passed. |

### Validation Results

Python commands ran from `backend/`. Integration checks used disposable PostgreSQL, Redis, and Chroma services.

| Check | Command | Result |
|-------|---------|--------|
| Default backend suite | `.venv/bin/pytest -q --tb=short` | 153 passed, 50 deselected. |
| Integration and legacy regressions | `.venv/bin/pytest -q -o addopts= tests/test_chat_api.py tests/test_research_api.py tests/test_research_migration.py tests/test_m6_research.py tests/test_m6_streaming.py tests/test_retrieval_api.py tests/test_m7_history.py tests/test_workspace_documents.py --tb=short --show-capture=no` | 31 passed. |
| Alembic | `.venv/bin/alembic check` | No schema differences detected. The PostgreSQL integration fixture also ran upgrade, downgrade to base, and re-upgrade. |
| Ruff and diff checks | `backend/.venv/bin/ruff check backend`, `backend/.venv/bin/ruff format --check backend`, and `git diff --check` from the repository root | Passed. |
| Independent routing probes | Replayed each P3 prompt through the ASGI chat API in a fresh workspace with fixture facts and a dispatch spy. | All three returned HTTP 200 with the expected clarification code. No probe returned a financial result or run ID, and no report was dispatched. |

### Issues Found

No blocking defects were identified within the re-verified scope.

| Prior issue | Re-verification result |
|-------------|------------------------|
| P3-01 | “What was Apple's net income growth in FY2024?” returned `unsupported_question`. Supported revenue growth, direct net income, and filing explanations still routed to their existing pipelines. |
| P3-02 | “What was Apple and Tesla's revenue in FY2024?” returned `out_of_scope` and named Tesla. Repeated metric phrases and comma-delimited company targets were also covered. |
| P3-03 | “Compare its major business risks with Microsoft.” returned `clarify_company` in a fresh workspace. A single eligible conversational referent or a clarifying reply preserved both comparison companies. |

### Verification Limitations

SEC facts, document evidence, and model responses came from fixtures. Live SEC and Gemini calls were outside the required verification scope. Both pytest runs emitted an upstream OpenTelemetry deprecation warning.

### Final Verdict

Phase 3 passed re-verification. The three routing defects are resolved in the reproduced scenarios, the original conversation and recovery workflows passed, and all mandatory checks succeeded.
