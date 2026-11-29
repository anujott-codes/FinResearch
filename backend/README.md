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
  uv run --locked pytest -m postgres
```

The PostgreSQL suite upgrades, downgrades to base and re-upgrades the test
schema. It requires a database name ending in `_test`. Use a disposable
database because the suite removes its M1 tables and data during the downgrade.
It then checks the schema against the models and exercises the auth API using
real database connections.
