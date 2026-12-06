# Web application and single-instance deployment

**Status** Accepted for M7 implementation. Deployment verification is pending.

The browser sends requests to one origin. Nginx routes application pages to
the standalone Next.js process and the API to FastAPI. The access token stays
in browser memory. FastAPI owns refresh rotation and the path-scoped HttpOnly
cookie. Next.js renders a public shell, and client views load protected data
after authentication. Browser code uses bearer fetch for both event streams.

Durable comparative history is a read-only projection of the existing research
runs. It applies the current saved-report visibility policy before pagination.
On a lost admission response the client can reuse the originating idempotency
key. Once it knows the run ID, the status endpoint is authoritative.

Production uses Docker Compose on one EC2 instance. PostgreSQL holds canonical
data, S3 holds originals, and Chroma can be rebuilt. Broker and control state
share a persistent no-eviction Redis instance. Evictable caches use a separate
instance. Nginx is the public entry point. The EC2 instance role supplies AWS
S3 credentials through the SDK chain. Local development continues to use the
explicit MinIO endpoint and credential pair.

The isolated local browser demo uses the same HTTP, storage and worker
interfaces with fixture SEC and model adapters. The production image excludes
the fixture entry point. The single host has no automatic failover and the
deployment runbook covers backup, restoration and worker recovery.

## M7 verification follow-up

Document Q&A narrows the eligible corpus using explicit filing scope in the
question before passages reach the answer generator. The fixture adapter adds
labeled synthetic risk excerpts so the browser can verify citation provenance.

Pending workspace deletions are discoverable through owner-only status routes
that expose minimal recovery metadata. Workspace content routes continue to
exclude deleting workspaces. The browser hides active views during cleanup
and lets the owner retry the existing deletion operation after reload.

The production environment file is used for Compose interpolation. Each
container receives an explicit set of environment variables, and CI checks
the resolved key sets with placeholder configuration.
