# Phase 2 unsupported research scope

- Task: phase_2_unsupported_research_scope
- Status: COMPLETED
- Created: 2026-12-09
- Dependencies: Phase 2 comparative reporting

## Objective

Prevent a comparative report from being admitted as complete when its requested scope includes unsupported company names or financial metrics.

## Current behavior

“Compare Apple and Microsoft’s EPS and major business risks in FY2024” previously saved a risk-only report marked complete. The unsupported-metric check exempted an entire question when any risk or explanation appeared. “Compare Apple and Tesla’s financial performance in FY2024” previously saved an Apple-only report marked complete. Company scope was inferred from known aliases and discarded unresolved names.

## Requirements and design

- FR-01. Parse requested financial outputs within clauses. Reject explicit requests for unsupported metrics, including when paired with qualifying evidence. Allow unsupported metric terms as subjects of qualitative questions.
- FR-02. Resolve names in explicit comparison company slots using the fixed Apple and Microsoft catalog. Return a clarification for ambiguous company scope. Apply default workspace scope only when the company scope is omitted. A company discussed in filing evidence does not become a comparison target.
- FR-03. Run the same check before admission and before worker planning, including the Gemini path. Return HTTP 422 with `detail.code = unsupported_question` and optional `detail.unsupported_items` containing `kind` and `label` for clear unsupported items. The composer displays the names and preserves the question. Previously admitted invalid requests fail with the existing clarification code and cannot save a report.
- NFR-01. Preserve explicitly requested supported company-year gaps, historical reports, progress, and existing provider behavior. Keep the database schema, dependencies, successful responses, and saved-report format unchanged.

## Acceptance criteria

- [x] AC-01. The two reproduced prompts return HTTP 422 naming EPS and Tesla respectively. Neither creates a run, dispatches a task, or saves a report.
- [x] AC-02. Regressions cover risk-first phrasing, earnings per share, TSLA, combined unsupported items, unnamed peers, and a previously queued run. Qualitative references to EPS or Tesla still pass scope validation. The worker rejects unsupported input before invoking Gemini.
- [x] AC-03. The three original Phase 2 acceptance queries, workspace defaults, aliases, known out-of-scope data, and saved-report reopening continue to work. In the browser, errors name unsupported items and leave the question editable.
- [x] AC-04. Re-run Phase 2 verification against this specification. Record fixture evidence and the status of live SEC/Gemini verification separately.

## Validation

Run the default and focused backend suites, including the PostgreSQL research API, retrieval, and Celery tests. Run Ruff check and format check. Run frontend lint, type checking, unit tests, and the webpack production build. Use Playwright on the isolated fixture Compose stack to verify admission errors and the original comparative reporting workflow.

## Verification Report

### Summary

- Status: PASSED
- Verified on: 2026-12-09
- Requirements passed: 4/4
- Acceptance criteria passed: 4/4
- Tests passed: 198/198 reported executions, including overlap between default and focused backend suites
- Blocking issues: 0

### Acceptance criteria results

| ID | Status | Evidence |
|----|--------|----------|
| AC-01 | PASS | The API regression asserts the exact error items, an empty dispatch list, and an empty research history after both rejected submissions. |
| AC-02 | PASS | Planner regressions cover aliases, combined omissions, unnamed peers, Unicode names, and qualitative context. The API regression admits an old request directly and verifies the worker records a failure and creates no report before provider planning. |
| AC-03 | PASS | The PostgreSQL and Chroma tests exercise all three acceptance reports and verify an out-of-scope MSFT request still saves explicit gaps. Playwright verifies the editable question, named errors, successful fixture reports, charts, citations, and reopening. |
| AC-04 | PASS | Fixture validation is recorded below. Live SEC and Gemini behavior was not verified. |

### Validation results

| Check | Command | Result |
|-------|---------|--------|
| Default backend | From `backend/`, `.venv/bin/pytest -q --tb=short` | 132 passed, 44 deselected, one upstream deprecation warning. |
| Focused backend | From `backend/`, `.venv/bin/pytest -q -o addopts= tests/test_research_api.py tests/test_research_graph.py tests/test_calculations.py tests/test_research_migration.py tests/test_m6_research.py tests/test_retrieval_api.py tests/test_m7_history.py --tb=short --show-capture=no` against isolated PostgreSQL, Redis, and Chroma | 55 passed, one upstream deprecation warning. |
| Backend quality | `backend/.venv/bin/ruff check backend`, `backend/.venv/bin/ruff format --check backend`, and `git diff --check` | Passed. |
| Frontend quality | `npm --prefix frontend run lint`, `npm --prefix frontend run typecheck`, and `npm --prefix frontend test` | Passed, seven unit tests. |
| Frontend build | `npm --prefix frontend run build -- --webpack` | Passed. |
| Playwright | From `frontend/`, `M7_BASE_URL=http://127.0.0.1:28080 M7_COMPOSE_PROJECT=finresearch-phase2 M7_WORKER_CONTROL=1 M7_PRIVATE_PDF=1 M7_BROWSER_CHANNEL=chrome npm run test:e2e -- --reporter=line` | Four passed against the isolated fixture stack. |

### Issues and limitations

No blocking defects were identified in the verified fix. Company detection uses explicit comparison syntax and the fixed workspace catalog. Live SEC retrieval and Gemini generation remain a separate, outstanding verification item for the broader Phase 2 workflow.

### Final verdict

Both reported omissions now produce a clarification before report admission. The original comparative workflows and supported out-of-scope gap behavior passed fixture verification.
