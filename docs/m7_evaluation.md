# M7 evaluation

## Local fixture measurements

The local working tree based on commit `00843ac` was measured on an Apple
Silicon Mac using Python 3.12.10 and Docker Desktop dependencies. The
benchmark uses the existing M6 deterministic SEC facts, seeded filing passages,
deterministic embeddings and model selection, and a real Celery worker. It
issues requests through a local test API. The browser suite separately exercises
the application through Nginx using the six checked-in filing fixtures.

Use the isolated test services and markers in the [backend README](../backend/README.md).
Run from the repository root with the test database, cache and Chroma settings
already configured.

```sh
M6_MEASUREMENT_OUTPUT=/tmp/finresearch-m7-measurement.json \
  uv --directory backend run --locked --extra observability pytest \
  -m 'postgres and m6' tests/test_m6_measurement.py
```

The measurement runs 30 reads of each kind under each cache condition. It
warms the disabled and warm conditions with one request pair and clears cache
keys before each cold sample outside the measured interval. Times are in ms.

| Cache state | Financial P50 | Financial P95 | Document search P50 | Document search P95 |
|---|---:|---:|---:|---:|
| Disabled | 16.38 | 20.15 | 16.21 | 20.63 |
| Cold | 19.08 | 21.02 | 20.22 | 22.83 |
| Warm | 15.82 | 17.32 | 14.55 | 18.69 |

| Report concurrency | Completed / submitted | Queue wait P50 | Queue wait P95 | Queue to completion P50 | Queue to completion P95 |
|---|---:|---:|---:|---:|---:|
| 1 | 12 / 12 | 43.51 | 868.51 | 124.33 | 962.77 |
| 4 | 12 / 12 | 219.84 | 1,234.45 | 281.36 | 1,293.63 |

Use the existing [M4 retrieval evaluation](m4_retrieval_evaluation.md) for the
labeled retrieval corpus and Recall@5 and MRR@5 methodology. The compact
browser fixtures use a different corpus and embedder and have no retrieval
score in this report.

## Cloud release evidence

The live release has yet to be measured. Record the deployed commit, image and
worker settings, SEC corpus and provider model, use the same question set for
repeatable timing, and report successful and failed runs separately. Rerun the
M4 retrieval protocol against the documented labeled corpus if publishing a
new retrieval result. Attach the public HTTPS demo recording after the release
smoke and authorization checks pass. Use the
[deployment runbook](m7_deployment.md) for the release and restore checks.

## Browser and backend checks

The backend suite ran against isolated PostgreSQL, MinIO, Redis, and Chroma
instances with the optional fixture measurement enabled. It passed 151 tests.
Ruff lint and format checks passed. The frontend lint, type check, four unit
tests, standalone Docker build, and Playwright fixture workflow also passed.
The browser workflow covers the four roadmap questions, PDF upload, citation
inspection, concurrent tab refresh, report recovery following a lost admission
response and disconnect, cross-owner report access, and report visibility after
scope changes. The report was checked at 375px and 1280px.

From `frontend/`, run `npm run lint`, `npm run typecheck`, `npm test`,
`npm run build`, and `M7_WORKER_CONTROL=1 npm run test:e2e` with the local
fixture demo running. Run `pytest -o addopts=''` from `backend/` with the
dedicated test service settings and `M6_MEASUREMENT_OUTPUT` enabled to match
the backend selection above.
