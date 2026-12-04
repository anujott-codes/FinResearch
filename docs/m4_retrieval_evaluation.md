# M4 retrieval evaluation

The [frozen manifest and labels](../backend/tests/fixtures/m4/questions.json)
identify six full AAPL and MSFT SEC filings by accession, raw-file SHA-256,
canonical chunk count, and projection configuration. The `sec-six-v2`
fingerprint covers every chunk in order, including its position, exact text
hash, heading and full source locator. The raw hashes from both freezes stay
in the manifest for provenance. A rerun reports its observed raw hashes and
compares the canonical fingerprints before scoring. The set contains 18
answerable queries and four negative queries. Each positive target is a
specific canonical passage identified by its content hash, heading and
verified original HTML anchor. The set covers qualitative paraphrases,
exact-term and statement lookups, wrong-year distractors, and missing scope
or evidence. It samples relevant passages, so recall is relative to the
labeled targets.

All six originals were downloaded from the SEC using the project’s configured
contact and processed with the M3 parser and chunker. They yielded 2,382
canonical chunks. The benchmark keeps only hashes, labels, and links in Git.
A disposable PostgreSQL preflight resolved all 18 positive labels and their
source locations from those chunks without hosted calls.

## Method

- Use the same public workspace and frozen queries throughout. Record dense
  first, then hybrid, then reranked. The ranking comparison shares one real
  query vector per positive question across the three modes.
- Recall@5 divides retrieved labeled targets by all targets for the question.
  MRR@5 uses the reciprocal rank of the first labeled target, or zero if it
  falls outside the top five. Average both over the 18 positive cases.
- Sample end-to-end retrieval service latency separately using new provider
  embeddings. Report the first request per mode and warm P50/P95, with sample
  counts. The warm P95 uses the nearest-rank calculation. The timing includes
  provider and database calls and omits HTTP route overhead and CLI pacing.
- Review six positive Q&A examples against the canonical excerpts and source
  locations. Count abstentions and errors on the four negative cases
  separately. A quote check verifies the excerpt’s presence. Review separately
  whether it supports the generated statement.
- Use hybrid by default. Promote reranking only if it improves at least one
  quality metric, reduces neither, and has no higher measured P95.

## Historical results for sec-six-v1

The 2026-12-03 run used normal M3 ingestion on a disposable SEC-only workspace.
All six jobs succeeded on their first attempt and published 2,382 chunks at
workspace index version 6. The live run used Python 3.12.10 on macOS 26.5.2
arm64, Chroma 1.5.9, Gemini Embedding 2 at 768 dimensions with the
`search-result-v1` query format, and FlashRank 0.2.10 with local TinyBERT.
The positive denominators were 18 questions and 18 labeled targets. Each
mode had one first-use sample and 22 warm samples, including two negative
queries with empty eligible corpora. There were no warm-up repetitions or
outlier removals. The measurements reflect one local run with a hosted
network dependency.

| Mode | Targets found | Recall@5 | MRR@5 | First use | Warm P50 | Warm P95 |
|---|---:|---:|---:|---:|---:|---:|
| Dense | 18/18 | 1.0000 | 0.6870 | 1,088 ms | 652 ms | 1,068 ms |
| Hybrid | 16/18 | 0.8889 | 0.7056 | 657 ms | 590 ms | 697 ms |
| Reranked | 11/18 | 0.6111 | 0.5046 | 1,466 ms | 657 ms | 776 ms |

**Hybrid remains the default.** It had the best mean reciprocal rank and the
lowest warm P95 in this sample. Dense recovered both targets that hybrid
missed, Apple FY2022 supplier disruption and FY2023 consolidated net sales.
The reranker missed all six labeled consolidated sales and revenue statement
targets, plus Apple FY2022 macroeconomic risk. It also had a higher warm P95
than hybrid. The labeled target can miss an alternate useful passage because
the benchmark samples specific evidence. [Evaluation command and prerequisites](../backend/README.md#verify-and-evaluate-m4).

The pinned FlashRank weights and Python 3.12 runtime passed local ranking
smoke tests on macOS arm64 and Linux arm64.

## Hosted document Q&A for sec-six-v1

The live review used hybrid retrieval and `gemini-3.1-flash-lite`. The
initial prompt produced repeated evidence IDs within a statement and quotes
over the response limit. The revised prompt asks for one short, verbatim
excerpt per claim and supplies the original Unicode punctuation. The API
continues to enforce the 240-character limit and canonical quote matching.

| Review group | Result | Observations |
|---|---|---|
| Six primary positive questions | 5 answered, 1 rejected | The Apple FY2022 supplier-risk answer exceeded the quote length limit and returned a sanitized 503 on the review and its targeted repeat. |
| Two supplemental labeled questions | 2 answered | Apple FY2023 technology disruptions and Microsoft FY2023 Azure competitors. |
| Four negative questions | 4 abstentions | Two filters yielded empty eligible sets. The model abstained on the two negatives that reached generation. |

The seven successful answers yielded 19 statements and 10 citation records.
All returned quotes matched their canonical passages after whitespace
normalization. The citation text hashes, section labels, and anchors matched
the original filings. The Microsoft FY2024 review found one excerpt that
supported the broad claim about ethical risk but left its privacy and human
rights examples to the surrounding cited passage. Exact-text validation
establishes provenance, and readers can inspect the full passage to verify
the statement's details.

A separate authenticated Microsoft FY2024 risk request returned five cited
statements. Looking up its first evidence UUID returned the same passage,
and its section anchor existed in the original HTML. [Microsoft FY2024 Form 10-K](https://www.sec.gov/Archives/edgar/data/789019/000095017024087843/msft-20240630.htm#item_1a_risk_factors).

## Clean replay for sec-six-v2

On 2026-12-04, a fresh SEC-only workspace published all six filings on the
first ingestion attempt. The database-only preflight passed with hosted
retrieval disabled and Chroma pointed at an unused port. The observed raw
hashes differed from all six v1 hashes and matched the v2 freeze. All
2,382 canonical chunks and 18 positive labels passed the v2 checks.

The replay used the same hardware, Python, Chroma, Gemini Embedding 2
configuration and local FlashRank TinyBERT as v1, with 22 warm latency
samples per mode and 18 positive ranking cases. Integration test activity
overlapped this replay on the same host. Latencies are descriptive of these
local runs.

| Mode | Targets found | Recall@5 | MRR@5 | First use | Warm P50 | Warm P95 |
|---|---:|---:|---:|---:|---:|---:|
| Dense | 18/18 | 1.0000 | 0.6870 | 979 ms | 612 ms | 891 ms |
| Hybrid | 16/18 | 0.8889 | 0.7333 | 674 ms | 512 ms | 625 ms |
| Reranked | 11/18 | 0.6111 | 0.5046 | 1,036 ms | 592 ms | 677 ms |

Hybrid remains the default. Dense had the highest recall. Hybrid had the
highest mean reciprocal rank and lowest warm P95 in this run.

Gemini 3.1 Flash-Lite returned cited answers for three of six primary
positive questions and four of six supplemental positive questions. Five
questions returned a retrieval-unavailable error during Q&A. All four
negative questions returned insufficient evidence. The seven successful
answers contained 16 statements and 10 citation records. The excerpts
matched the cited passages and the citation locations resolved in the
original stored filings. The Azure FY2022 answer described customers as
using the services where the cited text establishes their availability.
This is a limit of exact quote matching as a substantive support check.
