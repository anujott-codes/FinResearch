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
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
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
app identity only put/delete access under its workspace prefix. Reuse the same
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
