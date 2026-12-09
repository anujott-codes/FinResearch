# FinResearch backend

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/). Docker Compose is
required for the local database. From the repository root, prepare configuration
and start PostgreSQL:

```sh
cp -n .env.example .env
openssl rand -hex 32
docker compose up -d --wait postgres
```

Set `JWT_SECRET_HEX` in `.env` to the generated value. Keep the database URL
in sync with the Compose credentials and port. URL-encode special characters
in the URL password. Exported environment variables take precedence over the
root `.env`. The Compose example credentials are for local development only.

From `backend/`:

```sh
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

`GET /health` returns `{"status":"ok"}` and reports process liveness.
OpenAPI is at `/docs`. PostgreSQL is only needed by database-dependent
operations. If PostgreSQL is unavailable, start it, confirm its health,
verify the connection settings and rerun any pending migrations.

## Try authentication

Use a new local test account. The cookie jar and access token contain secrets.
Run the following in a Bash-compatible shell from `backend/`. The example
uses Python from the locked environment to extract the token.

```sh
api=http://127.0.0.1:8000/api/v1/auth
origin=http://127.0.0.1:8000
jar=$(mktemp)
credentials='{"email":"demo@example.com","password":"local demo password only"}'
curl -fsS "$api/register" -H 'Content-Type: application/json' -d "$credentials"
token=$(curl -fsS "$api/login" -c "$jar" -H 'Content-Type: application/json' \
  -d "$credentials" | uv run --locked python -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')
curl -fsS "$api/me" -H "Authorization: Bearer $token"
curl -fsS -o /dev/null -X POST "$api/refresh" -H "Origin: $origin" -b "$jar" -c "$jar"
curl -fsS -o /dev/null -X POST "$api/logout" -H "Origin: $origin" -b "$jar" -c "$jar"
rm -f "$jar"
unset token credentials
```

Registration returns 201 and the public user. Duplicate emails return 409.
Login and refresh return a bearer token valid for 15 minutes and set the
refresh cookie. Refresh rotates the cookie and preserves the family's original
seven-day expiry. Reuse of a consumed cookie during that window revokes the
family. Browser clients should serialize refresh requests. Logout clears the
cookie and revokes the presented session. Previously issued access tokens
remain valid until their signed expiry.

The cookie is host-only, HttpOnly, SameSite=Lax and scoped to `/api/v1/auth`.
`APP_ENV=local` allows HTTP for local development. In production, use
`APP_ENV=production`, HTTPS, private database access, distinct credentials
and a freshly generated signing key. Set `AUTH_ALLOWED_ORIGINS` to a JSON
array of exact trusted HTTPS origins. Refresh and logout require an allowed
`Origin` header. Login also validates the header when present. Keep
`.env`, bearer tokens and cookie jars private.

## Verify

From `backend/`:

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
```

For the PostgreSQL suite, create a dedicated empty database from the root:

```sh
docker compose exec -T postgres createdb -U finresearch finresearch_m1_test
```

From `backend/`, run the tests with credentials matching your local setup:

```sh
TEST_DATABASE_URL=postgresql+asyncpg://finresearch:local-dev-only@127.0.0.1:5432/finresearch_m1_test \
  uv run --locked pytest -m 'postgres and not minio'
```

The PostgreSQL suite upgrades, downgrades to base and re-upgrades the test
schema. It requires a database name ending in `_test`. Use a disposable
database because the suite removes application tables and data during the downgrade.
It checks the schema against the models and exercises auth and workspace operations
with real database connections.

## Start local document storage

In the root `.env`, set distinct values for `MINIO_ROOT_USER` and
`MINIO_ROOT_PASSWORD` (bootstrap administrator) and for
`STORAGE_ACCESS_KEY_ID` and `STORAGE_SECRET_ACCESS_KEY` (API credentials).
Use different passwords of at least eight characters and access keys of at
least three characters. Keep the app credentials private. If you change
`MINIO_PORT`, update `STORAGE_ENDPOINT_URL` too. The service publishes only the
S3 API on loopback. The first build compiles pinned MinIO Community and
`mc` releases from upstream source, and can take several minutes.

From the root, in a Bash-compatible shell:

```sh
docker compose config --quiet
docker compose build minio
docker compose up -d --wait postgres minio

# Set these shell variables to the same values used in .env.
# Omit them from shell history and avoid shell tracing.
docker compose exec -T minio finresearch-minio-bootstrap \
  "$STORAGE_BUCKET" "$STORAGE_ACCESS_KEY_ID" "$STORAGE_SECRET_ACCESS_KEY"
```

The bootstrap creates or reuses the private, unversioned bucket and grants the
app identity object read, put, and delete access under its workspace prefix. Reuse the same
parameters when repeating setup. Use a distinct identity for each bucket.
The service and volume persist across restarts. From `backend/` run
`uv sync --locked` and `uv run --locked alembic upgrade head` before starting
the API. PostgreSQL-only setup still supports health, authentication, workspace
metadata, document listing, and deletion of a workspace with no objects.

## Try a private PDF upload

Use the bearer token from the login example, before unsetting it. Set
`pdf_path` to a valid local PDF and use a second account's token for the
isolation check.

```sh
api=http://127.0.0.1:8000/api/v1
curl -fsS "$api/companies" -H "Authorization: Bearer $token"
workspace_id=$(curl -fsS "$api/workspaces" \
  -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -d '{"name":"Apple and Microsoft","companies":["AAPL","MSFT"],"fiscal_years":[2022,2023,2024]}' \
  | uv run --locked python -c 'import json, sys; print(json.load(sys.stdin)["id"])')
workspace_url="$api/workspaces/$workspace_id"
curl -fsS "$workspace_url/documents" -H "Authorization: Bearer $token" \
  -F "file=@$pdf_path;type=application/pdf"
curl -fsS "$workspace_url/documents" -H "Authorization: Bearer $token"
curl -sS -o /dev/null -w '%{http_code}\n' "$workspace_url/documents" \
  -H "Authorization: Bearer $other_token"
curl -fsS -X DELETE "$workspace_url" -H "Authorization: Bearer $token"
```

The upload accepts one PDF up to 10 MiB. Its format markers are checked and the
exact bytes are stored privately. Workspaces remain `pending` during M2.
The second account receives 404. Workspace deletion removes its stored
originals and returns 204 when cleanup finishes.

## Verify M2 against MinIO

Use a disposable PostgreSQL database ending in `_test` and a dedicated,
private MinIO bucket ending in `-test`. Run the bootstrap for the test bucket
with its own writer identity. Set `TEST_DATABASE_URL` and the
`TEST_STORAGE_BUCKET`, `TEST_STORAGE_ENDPOINT_URL`,
`TEST_STORAGE_ACCESS_KEY_ID`, and `TEST_STORAGE_SECRET_ACCESS_KEY` variables
to that bucket and writer. Set `TEST_STORAGE_READER_ACCESS_KEY_ID` and
`TEST_STORAGE_READER_SECRET_ACCESS_KEY` to an identity that can read and check
object absence in the test bucket. The local administrator on a disposable
MinIO instance can serve as the reader. From `backend/`:

```sh
uv run --locked alembic check
uv run --locked pytest -m 'postgres and not minio'
uv run --locked pytest -m 'postgres and minio'
```

## Recover interrupted storage operations

If workspace deletion returns 503, restore the database or MinIO connection
and retry DELETE as the owner. A workspace marked for deletion stays hidden
from ordinary reads and writes. A 404 after a retry can mean the first request
completed. Check PostgreSQL and the bucket if its outcome was uncertain.

With app writes paused and outstanding requests drained, reconcile as a local
storage operator. Allow any timed-out remote writes to settle, and take a
backup if the data must be retained.

1. Query `documents` for `workspace_id`, `storage_key`, `status` and
   `updated_at`. Check `workspaces.deletion_started_at` for pending deletions.
   Use administrator `mc ls --recursive` to inventory the dedicated bucket.
2. Preserve keys referenced by `uploaded` rows. If a committed row has a
   missing object, investigate the storage outage or restore the original
   before resuming writes.
3. For stale `uploading` rows on active workspaces, remove only their exact
   keys and delete those still-pending rows after confirming the keys are
   absent. Remove unreferenced keys after confirming they have no committed
   row in the database. Retry pending workspace deletion through the API
   after service recovery so it can remove the remaining keys and metadata.

A database downgrade removes M2 metadata independently of MinIO. Before
downgrading a database with documents, back up both stores or explicitly
dispose of the corresponding local test bucket.

## Start M3 ingestion

Start the optional services from the repository root.

```sh
docker compose --profile ingestion config --quiet
docker compose up -d --wait postgres minio redis chroma
uv --directory backend sync --locked
uv --directory backend run --locked alembic upgrade head
```

On Apple Silicon, Docker Desktop can run all four M3 services natively.
After startup, check the architecture of the images the containers are
actually using. This includes the locally built MinIO image.

```sh
for service in postgres minio redis chroma; do
  container=$(docker compose --profile storage --profile ingestion ps -q "$service")
  image_id=$(docker inspect --format '{{.Image}}' "$container")
  printf '%s ' "$service"
  docker image inspect --format '{{.Architecture}}' "$image_id"
done
```

Each service should report `arm64`.

Run the MinIO bootstrap again for the existing bucket and application identity
after rebuilding the image. M3 adds bounded `GetObject` access to the existing
private workspace object prefix. Use volume-backed local services and keep the
broker and Chroma ports on loopback. Redis databases 0 and 1 are the default
broker and public SEC cache databases. Deploy with separately provisioned
broker and cache services if either needs its own capacity or eviction policy.

To opt in, set `INGESTION_ENABLED=true` in the root `.env`. Set
`SEC_USER_AGENT` to your application name and a monitored email address and
`GEMINI_API_KEY` to a credential for the Gemini Developer API. If you change
ports, update the corresponding URLs. The worker uses Gemini
`gemini-embedding-2` with 768 dimensions. It sends extracted text chunks for
embedding. The originals remain in the private bucket. Consult current
[SEC access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)
before live ingestion.

For private PDF indexing, set `ALLOW_HOSTED_PRIVATE_PDFS=true` only when the
Gemini key belongs to a project with active Cloud Billing and you have
permission to send the selected document text to Google. This setting is an
operator attestation. Google describes limits on its data use for Paid Services,
including limited abuse-monitoring and legal-disclosure logging. Review the
[Gemini API terms](https://aistudio.google.com/docs/terms) and
[pricing](https://ai.google.dev/gemini-api/docs/pricing) for your project.
The default disallows hosted private-PDF ingestion. Routine tests use fixtures
and send neither queries nor PDF text to the provider.

After uploading a PDF on the Documents page, select it, confirm hosted
processing, and choose **Index selected PDFs**. The document list recovers job
progress from PostgreSQL after a reload. Use a PDF with selectable text.
Scanned images and encrypted PDFs cannot be indexed by the current parser.

The owner can delete a PDF from its document row. Confirm the filename to
remove the PDF from subsequent retrieval and start cleanup. If the row shows
**Cleanup pending**, use **Retry cleanup** after storage and Chroma recover.
Operators can also run `uv --directory backend run --locked python -m app.workers.reconcile`
from the repository root. The command recovers ingestion jobs and retries
pending PDF cleanup. Existing saved responses follow their original retention
rules. A removed PDF's evidence endpoint returns 404.

Run the API as above and start the ingestion worker in a dedicated terminal
from the root.

```sh
uv --directory backend run --locked celery -A app.workers.celery_app worker -Q finresearch_ingestion --concurrency=1
```

### Ingestion limits

| Stage | Limits |
|---|---|
| SEC fetch | 32 MiB per JSON response, 16 MiB per HTML response, a 30-second deadline including limiter wait, and at most two requests per second across SEC hosts. Responses must use identity encoding. |
| PDFs | 10 MiB per upload, 200 pages per document, and at most 60,000 parsed characters and 3,000 layout edges per page. |
| Extraction | 1 MiB of UTF-8 text and table headers combined per document. |
| Chunking | 1,500 characters per chunk and at most 1,000 chunks per document. Long text uses 150 characters of overlap. Repeated table headers and units must be under 750 characters combined. |
| Embeddings | 32 chunks per request. |
| Job execution | Three attempts per generation, a 600-second worker hard limit, and a 660-second claim lease. |

## Start and inspect an ingestion

Use the workspace URL and bearer token from the upload example. Start the entire
selected SEC scope with an empty body, or explicitly supply uploaded document
IDs. Example PDF-only request follows.

```sh
curl -fsS -X POST "$workspace_url/ingest" -H "Authorization: Bearer $token"
curl -fsS -X POST "$workspace_url/ingest" \
  -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -d "{\"include_sec\":false,\"document_ids\":[\"$pdf_id\"]}"
curl -fsS "$api/jobs/$job_id" -H "Authorization: Bearer $token"
curl -fsS "$workspace_url/documents" -H "Authorization: Bearer $token"
```

Set `pdf_id` from a successful PDF upload and `job_id` from the response.
Both original storage and document ingestion status are visible in document
listing. Use job status for errors that precede original storage. Retry failed
targets with the same POST after resolving the error. An indexed filing can
have a failed job with `missing_metrics` when SEC Company Facts lacks coverage.
Repeated successful requests return the existing job. Changing the workspace
scope while jobs are active returns 409.

## Recover M3 operations

After Redis or the worker returns, run the reconciler from the repository root.
It republishes committed queued work and handles processing attempts once their
leases expire. Run it again after any outstanding `next_attempt_at` or lease
has elapsed. Each invocation examines at most 100 jobs.

```sh
uv --directory backend run --locked python -m app.workers.reconcile
```

If Chroma lost its data or the embedding configuration must change, pause
ingestion starts for that workspace and finish or reconcile active jobs. Reset
the projection as an operator.

```sh
uv --directory backend run --locked python -m app.workers.reconcile --reset-index "$workspace_id"
```

The reset invalidates the workspace's published index before removing Chroma
data. Repeat it if cleanup reports an error. Resume the normal start endpoint
for the selected filings and authorized PDFs. A same-configuration rebuild
reuses canonical chunks and IDs. A changed configuration rereads the originals.

For the upgrade to `lxml-html-3`, use the reset for each workspace whose
existing SEC projection was built with an earlier HTML parser version. Finish
or reconcile active jobs before switching worker versions. Before resetting, record any
indexed PDF IDs from document listing. The reset removes the entire workspace
collection, including PDF vectors. Submit ingestion for the selected filings
and include the PDF IDs you want to restore if hosted private PDF embedding is
enabled. Poll the new runs to completion before relying on the rebuilt index.

Workspace deletion hides the workspace while it removes Chroma and its stored
and reserved object keys. Retry DELETE if an external service is unavailable.
If a remote mutation may have completed after a crash or timeout, pause writes,
allow in-flight remote requests to settle, and inventory the bucket and the
`workspace-<uuid>` collection against PostgreSQL. Preserve originals linked
to `uploaded` PDF and `stored` SEC rows. Keep reserved SEC keys for retry
unless deliberately abandoning the corresponding job and document. Verify a
hidden workspace's keys and collection are absent before treating cleanup as
finished. Use the same inventory before downgrading to M2, keeping all PDFs
and backing up public facts and original filings when needed.

## Verify M3

Use the PostgreSQL and MinIO test prerequisites above and add
`TEST_INGESTION_BROKER_URL`, `TEST_INGESTION_CACHE_URL`, and `TEST_CHROMA_URL`
for disposable Redis database namespaces and a dedicated local Chroma
instance. The integration tests start a real prefork worker and inject the SEC
fixture HTTP transport and a deterministic embedder.

```sh
uv --directory backend run --locked pytest
uv --directory backend run --locked pytest -m 'postgres and not minio and not ingestion'
uv --directory backend run --locked pytest -m 'postgres and minio and not ingestion'
uv --directory backend run --locked pytest -m 'postgres and ingestion'
uv --directory backend run --locked ruff check .
uv --directory backend run --locked ruff format --check .
```

For an opt-in real Gemini smoke test, configure the Gemini key and send two
synthetic text chunks. Verify the count and dimensions, then verify that the
vectors can be written to an isolated Chroma collection.

```sh
uv --directory backend run --locked python - <<'PY'
import asyncio
from uuid import uuid4

import httpx

from app.ai.embeddings import GeminiEmbedder, check_vectors
from app.ai.indexing import ChromaIndex
from app.core.config import IngestionSettings


async def main():
    settings = IngestionSettings()
    key = settings.gemini_api_key.get_secret_value()
    if not key:
        raise SystemExit("Configure GEMINI_API_KEY before the live smoke test")
    async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
        embedder = GeminiEmbedder(http, key)
        vectors = await embedder.embed(["Public test paragraph one", "Public test paragraph two"], None)
        check_vectors(vectors, 2, 768)
        workspace_id = uuid4()
        index = ChromaIndex(http, settings.chroma_url)
        try:
            collection = await index.ensure_collection(workspace_id, embedder.identity, 768, None)
            await index.upsert(collection, ["one", "two"], vectors, [{"test": True}, {"test": True}])
        finally:
            await index.delete(workspace_id)
        print("Gemini returned two 768-dimensional vectors and Chroma accepted both.")


asyncio.run(main())
PY
```

## Start M4 retrieval and document Q&A

Search uses PostgreSQL and the existing Chroma HTTP server. From the repository
root, start `docker compose up -d --wait postgres chroma` and follow the normal
API setup. The Redis broker, MinIO, and the Celery worker are needed when
ingesting or rebuilding documents. Already published M3 workspaces can be
searched while ingestion is off. If Chroma returns a projection error, follow
the M3 reset and rebuild procedure for that workspace once ingestion is paused.

In the root `.env`, set `RETRIEVAL_ENABLED=true` and use an authorized
`GEMINI_API_KEY`. The default `RETRIEVAL_MODE=hybrid` combines dense and
lexical results. `dense` and `reranked` are also selectable per request.
Enable `DOCUMENT_QA_ENABLED=true` and set `DOCUMENT_QA_MODEL` to a Gemini
Developer API model that supports token counting and structured generation.
The M4 live evaluation used `DOCUMENT_QA_MODEL=gemini-3.1-flash-lite`.
The two route switches are independent. Both search and Q&A send the question
to Gemini for embedding. Q&A also sends selected passages to Gemini for token
counting and generation. Providers can charge for usage. Enable
`ALLOW_HOSTED_PRIVATE_QA=true` only when the key belongs to an actively billed
project and you have permission to disclose the passages. PDF passages enter
hosted Q&A only when that flag and `ALLOW_HOSTED_PRIVATE_PDFS` are both true.
The workspace owner can search or resolve published PDF evidence without
enabling its use in generated answers. Review [Gemini data use terms](https://ai.google.dev/gemini-api/terms)
and [pricing](https://ai.google.dev/gemini-api/docs/pricing) before enabling
the hosted routes.

For a browser check, choose **Filing Q&A**, enable **Search uploaded PDFs
only**, and ask about a distinctive phrase in an indexed PDF. Inspect the
citation for the filename and page. Delete the PDF, then repeat the same
question to verify that the deleted evidence is excluded.

### Try M4 retrieval

Use the workspace URL and bearer token from the upload example. The workspace
must have published text from the Microsoft FY2024 filing. The first command
saves the local search response temporarily to extract its first evidence ID.

```sh
question='{"query":"What risks did Microsoft describe for harmful AI output?","filters":{"companies":["MSFT"],"fiscal_years":[2024]},"mode":"hybrid"}'
result_file=$(mktemp)
curl -fsS "$workspace_url/documents/search" -H "Authorization: Bearer $token" \
  -H 'Content-Type: application/json' -d "$question" > "$result_file"
evidence_id=$(uv run --locked python -c 'import json,sys; print(json.load(sys.stdin)["passages"][0]["evidence_id"])' < "$result_file")
rm -f "$result_file"
curl -fsS "$workspace_url/evidence/$evidence_id" -H "Authorization: Bearer $token"
curl -fsS "$workspace_url/query" -H "Authorization: Bearer $token" \
  -H 'Content-Type: application/json' -d "$question"
```

Both POST routes accept up to 16 KiB of encoded JSON, including whitespace.
Larger bodies return `413 Content Too Large` before JSON parsing. The
1,000-character limit on the trimmed question still applies.

An empty search returns an empty passages array. Q&A returns
`insufficient_evidence` when its context cannot support an answer.
Evidence lookup returns the canonical passage and source, including a SEC
fragment when available or the private PDF filename and page. A 409 reporting
a corpus change can be retried. A 409 reporting the 12,000-chunk workspace limit
requires narrowing the selected filing scope or using a smaller workspace.
Filtering a request does not reduce the workspace-wide limit. Each request
returns up to five passages. The workspace owner can compare the evidence text
with the original filing or PDF, including when a quote supports only part
of a generated statement.

### Provision local reranking

Install the optional extra from `backend/` using
`uv sync --locked --extra reranking`. Create a local directory outside the
repository and point `RETRIEVAL_RERANKER_CACHE_DIR` at it. Download the pinned
[FlashRank TinyBERT archive](https://huggingface.co/prithivida/flashrank/blob/923ebeb7bea0966f7d369d3f6293fc8faf37110a/ms-marco-TinyBERT-L-2-v2.zip).
Its SHA-256 is
`752eddf1c5ece3c5e6115e9ab52eb3b16436bbf9b3a091cbb62b5b8eadc47105`.
The [model repository](https://huggingface.co/prithivida/flashrank) identifies
the model assets as CC BY-SA 4.0. Credit Prithivi Da and FlashRank if redistributing
them. The [FlashRank code](https://github.com/PrithivirajDamodaran/FlashRank)
is distributed separately under Apache-2.0.

After verification, extract the `ms-marco-TinyBERT-L-2-v2/` directory into that
cache directory. It contains the ONNX model and four tokenizer/configuration
files. For example, from within the cache directory:

```sh
printf '%s  %s\n' \
  752eddf1c5ece3c5e6115e9ab52eb3b16436bbf9b3a091cbb62b5b8eadc47105 \
  ms-marco-TinyBERT-L-2-v2.zip | shasum -a 256 -c
unzip -n ms-marco-TinyBERT-L-2-v2.zip 'ms-marco-TinyBERT-L-2-v2/*'
```

A request asking for `reranked` returns 503 if the extra or weights are
unavailable. Model loading and scoring run locally. The API does not download
model files.

### Verify and evaluate M4

Use a disposable PostgreSQL database ending in `_test` and disposable Chroma,
as described above. Set `TEST_DATABASE_URL` and `TEST_CHROMA_URL`. From
`backend/` run:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked pytest -m 'postgres and retrieval'
uv run --locked ruff check .
uv run --locked ruff format --check .
```

Ingest all six full public filings with M3 in a fresh SEC-only workspace and
wait for publication. From `backend/`, check the published corpus and labels
before starting the benchmark.

```sh
uv run --locked python -m app.ai.evaluation \
  --workspace-id "$workspace_id" --validate-only
```

This preflight reads PostgreSQL without a Gemini key or a Chroma request. It
checks all 2,382 published chunks against the `sec-six-v2` fingerprints and
reports the current and freeze-time raw file hashes. Fresh SEC downloads can
have different raw hashes while producing the same ordered chunks. If a
canonical fingerprint differs, inspect the named filing and the pinned M3
parser and chunker versions before creating a new benchmark version.

Enable authorized Gemini retrieval and provision the local reranker. Run the
following from `backend/`, substituting the disposable workspace UUID.

```sh
uv run --locked --extra reranking python -m app.ai.evaluation \
  --workspace-id "$workspace_id" --modes dense hybrid reranked \
  --questions tests/fixtures/m4/questions.json --interval 1
```

Pass `--modes dense` for the initial dense-only experiment. Pass `--qa` for
the additional public-question and citation review with the configured
generation model. It returns candidate answers as JSON for manual review.
The evaluator validates the corpus against the checked-in manifest and
disables private passage egress. See [the evaluation record](../docs/m4_retrieval_evaluation.md)
for the dataset, metrics, and run details.

## Run M5 research

From the repository root, start PostgreSQL and apply the M5 migration.

```sh
docker compose up -d --wait postgres
uv --directory backend sync --locked
uv --directory backend run --locked alembic upgrade head
uv --directory backend run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Exact financial questions need normalized M3 facts and a workspace that
selects the corresponding company and fiscal year. Growth also needs the
prior year selected. The local templates accept the company name or ticker,
a fiscal year such as `FY2024` or `2024`, and one of revenue, net income,
operating income, total assets, total liabilities, revenue growth, net profit
margin, operating margin or revenue CAGR. CAGR needs explicit endpoints.
These templates work with PostgreSQL alone. The API returns exact USD strings
or percentages rounded to four decimal places and cites the selected SEC
observation. A missing fact, unsupported FY2021 dependency, or out-of-scope
dependency appears as a gap.

Hosted planning and SEC excerpt selection are off by default. To enable them
for a disposable public SEC workspace, start Chroma, publish the six public
filings through M3, and set these values in the root `.env`. Reuse a Gemini
Developer API key in `GEMINI_API_KEY`.

```dotenv
RETRIEVAL_ENABLED=true
RESEARCH_HOSTED_ENABLED=true
RESEARCH_MODEL=gemini-3.1-flash-lite
```

Hosted research sends the question and applicable filters for planning,
queries for embedding, and bounded excerpts from selected SEC 10-Ks for
evidence selection. User-entered questions can contain sensitive text.
Uploaded PDF passages are excluded from M5 under both private PDF settings.
Gemini usage can be billable. The M4 document Q&A flags and contract remain
independent. Review the [Gemini API terms](https://aistudio.google.com/docs/terms)
and [pricing](https://ai.google.dev/gemini-api/docs/pricing) before opting in.

### Try the research routes

Set `workspace_url` and `token` as in the authentication and workspace setup.
With `workflow` omitted, `/query` continues to run M4 Q&A.

```sh
for question in \
  '{"workflow":"research","query":"What was Apple revenue in FY2024?"}' \
  '{"workflow":"research","query":"Calculate Microsoft FY2024 revenue growth."}' \
  '{"workflow":"research","query":"What were the key business risks for Microsoft in FY2024?"}'
do
  curl -fsS "$workspace_url/query" -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/json' -d "$question"
done

curl -fsS -i "$workspace_url/research" -H "Authorization: Bearer $token" \
  -H 'Content-Type: application/json' \
  -d '{"query":"Compare Apple and Microsoft revenue growth, profitability and major business risks between FY2022 and FY2024; generate a report with evidence."}'
```

Comparative research requires the background services described below. Submission
returns `202` with a run status `Location`. The expected outcome for the full
historical comparison is partial because FY2022 YoY growth requires FY2021.
Read the status until it provides the completed `report_id`, then fetch the saved report.

```sh
api_url=http://127.0.0.1:8000/api/v1
curl -fsS "$api_url/research/$run_id" -H "Authorization: Bearer $token"
curl -fsS "$api_url/reports/$report_id" -H "Authorization: Bearer $token"
```

Saved reports retain the fact observations used at creation. The target and
input company/year pairs must remain selected, and every cited chunk must
remain published. Removing a selected pair, deleting the workspace, or
invalidating cited chunks can make a saved result return `404`. A publish or
scope change during an interactive request can return `409`. A background run records
its terminal failure in the status response. Use an idempotency key when
retrying a submission after a connection failure.

### Verify M5

Use a dedicated asyncpg `TEST_DATABASE_URL` ending in `_test` and disposable
`TEST_CHROMA_URL`. From `backend/` run:

```sh
uv run --locked pytest
uv run --locked pytest -m 'postgres and research'
uv run --locked pytest -m 'postgres and retrieval'
uv run --locked pytest -m 'postgres and not minio and not ingestion and not retrieval'
uv run --locked ruff check .
uv run --locked ruff format --check .
```

Run the four examples with the full public corpus for the hosted smoke.
Verify Apple's FY2024 revenue of `391035000000` USD and Microsoft's FY2024
revenue growth of `15.6700` percent. Inspect the risk excerpts and source
locators for relevance and verify that the comparative report can be fetched
again. Routine tests replace the hosted providers.

## Run M6 background research

From the repository root, start PostgreSQL and Redis. Add Chroma when serving
filing searches or document Q&A. Apply the migration before starting the API
and workers. MinIO is only needed for storage and ingestion workflows.

```sh
docker compose up -d --wait postgres redis chroma
uv --directory backend sync --locked
uv --directory backend run --locked alembic upgrade head
uv --directory backend run --locked celery -A app.workers.celery_app worker -Q finresearch_research --concurrency=1
```

In a separate terminal, supervise the reconciler.

```sh
uv --directory backend run --locked python -m app.workers.research_reconcile --watch
```

Set `RESEARCH_BACKGROUND_ENABLED=true` before starting the API. For ordinary
comparative questions, configure hosted planning in the worker using the M5
settings above. The verification suite uses a local deterministic planner. Enable
`M6_CACHE_ENABLED` and `M6_RATE_LIMITS_ENABLED` to exercise local cache and
admission controls. Production enforces limits even when the local opt-in flag
is false. For direct development traffic run Uvicorn with `--no-proxy-headers`.
Behind a reverse proxy, restrict Uvicorn's forwarded-IP allowlist to the proxy
and configure the proxy to replace untrusted forwarding headers.

Submit with an optional `Idempotency-Key` to recover a run ID after a lost
response. The `Location` header now points at the run, and GET status includes
a report ID after completion. The status endpoint also works during progress
Redis outages.

```sh
curl -fsS -i "$workspace_url/research" \
  -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: compare-fy22-fy24-01' \
  -d '{"query":"Compare Apple and Microsoft revenue growth, profitability and major business risks between FY2022 and FY2024; generate a report with evidence."}'

curl -fsSN "$api_url/research/$run_id/events" -H "Authorization: Bearer $token"
curl -fsS "$api_url/research/$run_id" -H "Authorization: Bearer $token"
curl -fsS "$api_url/reports/$report_id" -H "Authorization: Bearer $token"

curl -fsSN "$workspace_url/query" \
  -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -H 'Accept: text/event-stream' -d '{"query":"What are the major business risks?"}'
```

A browser client can use bearer-authenticated `fetch` and parse event frames.
Reconnecting to a report stream sends current durable state. Intermediate
progress is best effort. A document-Q&A result arrives as one validated event.
When a token expires, refresh it and open a new connection with the new token.

| Failure | Behavior and recovery |
|---|---|
| Broker publication fails after commit | The submitted run stays queued. Restore the broker and let the reconciler publish it. Run the same reconcile command without `--watch` for a one-shot scan. |
| Worker exits mid-attempt | Recovery starts after the lease expires. The next attempt uses a new generation and stale deliveries cannot commit. |
| Redis Pub/Sub fails | Status polling in the stream and ordinary GETs continue. |
| Cache Redis fails | Reads use canonical lookups and retrieval. Existing scope and citation guards apply. |
| Enabled limiter Redis fails | Protected admission routes return `503`. Status and report GETs continue. Clearing limiter keys resets quotas. |

Local defaults put broker, SEC cache, M6 cache and M6 control keys in Redis
databases 0 through 3 respectively. Use a separate non-evicting broker/control
service and evictable cache service in deployment. For metadata-only Langfuse
tracing, install `uv sync --locked --extra observability` from `backend/` and
set the three `M6_TRACE_*` connection values plus `M6_TRACE_ENABLED=true`.
Structured local logs are available independently of Langfuse.

Downgrading to M5 preserves completed runs and reports and removes queued,
running and failed M6 rows. Stop admissions, research workers and the
reconciler before downgrade. Back up the database if retaining those rows matters.

### Verify and measure M6

Use a dedicated PostgreSQL database ending in `_test`, disposable Chroma,
and `TEST_M6_REDIS_URL` pointing to a disposable Redis database from 10 to 13.
The following two logical databases are used for test control and cache data.
Run from `backend/`.

```sh
uv sync --locked --extra observability
uv run --locked --extra observability pytest -m 'postgres and m6'
M6_MEASUREMENT_OUTPUT=/private/tmp/finresearch_m6_measurement.json \
  uv run --locked pytest -m 'postgres and m6' tests/test_m6_measurement.py
```

The fixture benchmark provisions the workspace and uses deterministic providers.
For a running service with an existing workspace and seeded evidence, set
`M6_MEASUREMENT_TOKEN` and run the CLI below. Pass the API and worker log paths
with repeated `--log` options for counters and durable timing. For comparisons,
hold workspace, corpus and workload constant while changing cache settings.
Enable admission quotas during operational testing and disable them only in a
local isolated measurement when measuring above the configured rate.

```sh
uv run --locked python -m app.ai.m6_measurement --workload reads \
  --workspace "$workspace_id" --samples 30 --log "$api_log"
uv run --locked python -m app.ai.m6_measurement --workload reports \
  --workspace "$workspace_id" --samples 12 --concurrency 4 --log "$worker_log"
```

## Run the M7 browser demo

See the [deployment runbook](../docs/m7_deployment.md#local-fixture-demo) for
the browser demo using fixture SEC data, real local persistence and an isolated
Compose project. The application uses the production image without fixture
adapters for the hosted deployment.

### Unified workspace chat

Apply the backend migrations, including revision 0008, before starting the
API. Use an existing workspace and access token. Each workspace has one
conversation. The API chooses between financial lookup, document Q&A, and
comparative reports based on the message and recent conversation context.

Run the migration from the repository root.

~~~sh
uv --directory backend run --locked alembic upgrade head
~~~

Send a message with a fresh client message UUID.

~~~sh
client_message_id="$(uuidgen)"
curl -sS "$workspace_url/chat" \
  -H "Authorization: Bearer $token" \
  -H "Content-Type: application/json" \
  --data "{\"client_message_id\":\"$client_message_id\",\"message\":\"What was Apple's revenue in FY2024?\"}"
~~~

Reuse that UUID and message after an uncertain delivery. Use a new UUID for
each follow-up, such as “What about the previous year?” or “Calculate the
growth percentage.” If chat asks for clarification, send the missing
information as the next message. Only one inline question per workspace
runs at a time. A queued report allows subsequent questions.

~~~sh
curl -sS "$workspace_url/chat?limit=20" \
  -H "Authorization: Bearer $token"
~~~

History returns each page in chronological order. Pass its `before` cursor
to retrieve older turns. The assistant response includes `status`, display
`text`, and the applicable `financial`, `document`, or `report` payload.
Financial values use the existing exact string representation. A report
with `queued` or `running` status includes a `run_id`. Poll history or follow
`/api/v1/research/{run_id}/events` with bearer authentication. A completed
report appears in the original turn with its comparison rows, chart series,
and citations. If an inline turn expires as `chat_interrupted`, submit it
again with a new UUID.

Company- or year-specific document questions use SEC filings. General document
questions can use any workspace evidence eligible for answering. To ask about a
specific indexed PDF, name the file in the message. PDF answers require both
existing private-hosting options. A source deletion or scope change can make
a historical assistant response unavailable while preserving its user message.
The existing standalone research routes continue to work.
