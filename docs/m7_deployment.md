# Deploy and recover the M7 demo

## Local fixture demo

From the repository root, start the isolated fixture project. It binds the
browser entry point and dependency ports to loopback. The checked-in fixture
credentials are public and belong only to this demo.

```sh
docker compose --project-name finresearch-m7 --env-file .env.demo.example \
  -f docker-compose.yml -f compose.demo.yml --profile ingestion --profile storage \
  up -d --build --wait
```

Open `http://127.0.0.1:8080`. Create an account and select both companies and
FY2022–2024. In **Documents**, choose **Import SEC filings** and wait for
indexing. Run the four roadmap questions from **Research**. Open a source and
return to the completed report through **History**. The demo uses recorded
public SEC inputs, labeled synthetic risk passages, and deterministic model
adapters. After updating the fixture corpus, create a new workspace to ingest
it. Use synthetic PDFs for upload checks.

For live SEC and hosted models locally, copy the demo environment example to
a private file and replace the demo secret values. Set
`DEMO_BACKEND_TARGET=production`, `DEMO_API_MODULE=app.main`,
`DEMO_WORKER_MODULE=app.workers.celery_app`, and `M7_FIXTURE_MODE=0`. Supply
the SEC contact User-Agent, Gemini API key, research model and Q&A model. Run
with a separate Compose project and unused loopback ports to avoid mixing
its Chroma data with the fixture embedding identity.

For authorized private uploads in the live local stack, set
`ALLOW_HOSTED_PRIVATE_PDFS=true` in the private Compose environment file and
recreate the API and ingestion worker. For hosted PDF answers, also set
`ALLOW_HOSTED_PRIVATE_QA=true` and follow the provider data-use requirements in
the [backend runbook](../backend/README.md#start-m4-retrieval-and-document-qa).
Both flags default to off. Use a PDF with selectable text for verification.

Run `npm ci` and `npx playwright install chromium` from `frontend/` before
the browser check. Run `M7_WORKER_CONTROL=1 npm run test:e2e` with the fixture
stack above. The tests pause fixture ingestion during a browser reload and
fixture research during navigation. To include the private PDF workflow,
prefix the fixture Compose startup command with
`ALLOW_HOSTED_PRIVATE_PDFS=true ALLOW_HOSTED_PRIVATE_QA=true` and add
`M7_PRIVATE_PDF=1` to the browser test command. The fixture adapters use
synthetic PDF text and deterministic providers. Use `M7_BROWSER_CHANNEL=chrome`
to run the tests with an installed copy of Chrome.

## Prepare EC2

- Use an EC2 instance with an instance profile scoped to
  `arn:aws:s3:::YOUR_BUCKET/workspaces/*` and `s3:GetObject`,
  `s3:PutObject`, and `s3:DeleteObject`. Create a private regional bucket
  with S3 Block Public Access and default encryption. Keep original-file
  backup retention compatible with workspace deletion. The demo uses an
  unversioned active bucket. Any separately retained snapshot needs its own
  retention and access policy.
- Require IMDSv2 and verify the container hop limit allows API and worker
  access to temporary role credentials. Restrict host administration to a
  trusted source. Expose HTTP and HTTPS through the security group and keep
  all dependency ports private. Use a dedicated host volume with room for the
  database, Chroma and image builds.
- Point DNS to the instance. Install Docker Compose and Certbot. Use
  `certbot certonly --standalone -d YOUR_HOST` for first issuance before Nginx
  starts. Create `/var/www/finresearch-acme` for subsequent webroot challenges.
  Configure recurring `certbot renew --webroot -w /var/www/finresearch-acme`
  with a deploy hook that runs `compose exec -T nginx nginx -s reload`.
  Test the renewal flow with Certbot dry-run.
- Copy `.env.production.example` to `/etc/finresearch/production.env`
  with mode 0600. Configure the exact HTTPS origin, a generated signing key,
  the PostgreSQL URL with service hostname `postgres`, and approved provider
  credentials and models. Compose uses this file for interpolation, and the
  production service definitions select which variables enter each container.
  Alembic receives its database URL, the research reconciler also receives the
  broker URL, and only FastAPI receives the JWT signing key. Budget for provider traffic before opening public
  registration. Keep both hosted private PDF flags disabled for the public demo.

## Release

Run these commands from the release checkout with its commit SHA stored in
`RELEASE` in the private environment file. Use the same Compose project name
for every release on the host.

```sh
compose() {
  docker compose --project-name finresearch --env-file /etc/finresearch/production.env -f compose.production.yml "$@"
}
compose config --quiet
compose build api web
compose up -d --wait postgres redis-control redis-cache chroma
compose run --rm migrate
compose up -d --no-build --wait
compose exec -T nginx nginx -t
compose exec -T nginx nginx -s reload
```

On an upgrade with incompatible application behavior, stop admissions and drain
or stop workers before applying Alembic. Record the commit, migration head and
image digest. Smoke test the HTTP redirect, TLS certificate, auth cookies, a
real filing ingestion, both event streams, and report recovery across a client
disconnect. Verify with two accounts. Check role-authorized object writes and
reads through the application and confirm the bucket and dependency ports
are private. The public `/health` route tests API liveness only.

Schedule `compose exec -T ingestion python -m app.workers.reconcile` from a
host timer using the same working directory and environment file. This
recovers stalled ingestion and retries pending PDF deletions. The
Compose-managed research reconciler runs continuously. Use the backend
runbook for rebuilding Chroma from canonical sources.

## Backup and rollback

Create a custom-format PostgreSQL dump and place it in encrypted,
access-controlled backup storage with an explicit retention period. Record
the release and migration head with the dump. Retain originals according to
the bucket recovery and deletion policy.

```sh
compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > /secure/backup/finresearch.dump
pg_restore --exit-on-error --no-owner --dbname "$ISOLATED_RESTORE_DATABASE" /secure/backup/finresearch.dump
```

Rehearse with a fresh, isolated database and a staging instance pointed at the
restored data and an authorized copy of retained originals. Check a report and
its evidence and verify one retained original. Record the recovery duration
and the last confirmed backup. If an application rollback is schema-compatible,
use the previous release’s images and restart Nginx so upstreams resolve for
that release. If it is incompatible, pause admissions and workers, restore
into an isolated target, verify it, then switch over. Keep the prior database
available while validating the restore. [Backend recovery instructions](../backend/README.md)
