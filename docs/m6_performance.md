# M6 local performance measurement

Measured December 5, 2026 on a MacBook Air M2 with 8 GB RAM, macOS-26.5.2-arm64-arm-64bit, and Python 3.12.10. The run used the locked backend dependencies and the local Compose PostgreSQL 17, Redis 7.4 and Chroma 1.5.9 services. The API ran over loopback HTTP using Uvicorn, and comparative reports used one Celery prefork process.

## Financial lookup and document search

The workload repeated an AAPL FY2024 revenue query and a dense search against fixture SEC passages. The same workspace, projection, questions and settings were used across cache conditions. Each condition contains 30 measured requests per route. Cold samples clear the dedicated test cache before timing. Warm-up requests are separate from measured requests. The harness asserts that the returned bodies, including evidence references, match across conditions. P50 uses the median. P95 uses the nearest-rank method. All timings are in milliseconds.

| Cache | Samples per route | Financial P50 / P95 | Search P50 / P95 |
|---|---:|---:|---:|
| Disabled | 30 | 16.28 / 20.52 | 15.37 / 19.62 |
| Cold | 30 | 18.75 / 28.24 | 20.30 / 26.65 |
| Warm | 30 | 16.24 / 20.09 | 14.51 / 15.73 |

| Cache | Fact hits / reads | Rank hits / reads | Vector hits / reads | Preliminary preferred-fact scans | Query embeddings | Dense ranking calls |
|---|---:|---:|---:|---:|---:|---:|
| Disabled | — | — | — | 30 | 30 | 30 |
| Cold | 0/30 | 0/30 | 0/30 | 30 | 30 | 30 |
| Warm | 30/30 | 30/30 | — | 0 | 0 | 0 |

Warm results eliminated the repeated preliminary fact scans, query embeddings and dense ranking calls. Canonical financial verification continued to read PostgreSQL. Warm ranked results bypassed the vector cache, so the warm vector hit rate was undefined for this workload. Local Redis and validation overhead made the latency effect workload dependent. These results measure work avoided with fixture providers and cannot establish latency or cost savings with a hosted model.

## Comparative reports

The report workload used the SEC fixture facts and a deterministic planner. The report worker fixture omits hosted document retrieval, so completed reports retain their documented evidence gaps. Admission is measured at the HTTP client. Queue wait and total duration use PostgreSQL timestamps. Total duration starts at durable admission and ends at completion. The job success denominator is every submitted sample in each condition.

| Client concurrency | Completed / submitted | Admission P50 / P95 | Queue wait P50 / P95 | Total P50 / P95 |
|---:|---:|---:|---:|---:|
| 1 | 12/12 | 26.91 / 40.92 | 35.00 / 797.50 | 109.38 / 889.56 |
| 4 | 12/12 | 43.80 / 63.06 | 189.06 / 1219.50 | 264.69 / 1279.04 |

No paid provider calls were made. The results do not estimate hosted model spend, production capacity, or an availability target.

## Reproduce

Configure the disposable services as described in the [backend runbook](../backend/README.md#verify-and-measure-m6). From `backend/` run:

```sh
M6_MEASUREMENT_OUTPUT=/private/tmp/finresearch_m6_measurement.json \
  uv run --locked pytest -m 'postgres and m6' tests/test_m6_measurement.py
```
