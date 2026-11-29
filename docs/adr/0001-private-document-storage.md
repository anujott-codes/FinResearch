# Private document storage lifecycle

**Status** Accepted for M2.

PostgreSQL owns document metadata and workspace ownership. An unversioned, private bucket holds each original at a key generated from its workspace and document IDs. The database and bucket have independent commit points. Preserve recovery information in PostgreSQL before changing the bucket.

## Upload

1. Authorize the workspace and validate and hash the bounded file.
2. Under the workspace row lock, reserve the generated key in an `uploading` row and commit.
3. Reacquire the lock and confirm the workspace is still active and the reservation exists. Hold the lock through the single-object PUT and the commit that makes the row `uploaded`.

A timeout can leave the outcome of PUT or commit uncertain. The API lists rows committed as `uploaded`. A reservation for a failed or interrupted upload stays hidden and retains the key for later deletion or operator reconciliation.

## Workspace deletion

1. Acquire the same workspace lock and commit `deletion_started_at` to hide the workspace and prevent further mutations.
2. Reacquire the lock. Delete the keys for every document row, including reservations. Missing keys are safe to replay. Commit deletion of the workspace after all object deletions report success.

An interrupted or partially failed deletion keeps its marker and metadata. The owner can retry the same endpoint after storage recovers. A remote operation may outlive a client timeout. The backend runbook covers reconciliation after writes drain, including keys whose workspace has already been removed.

Workspace-level locks can delay other mutations on the same workspace while storage I/O runs. The SDK uses bounded connection and idle-read timeouts and retries. Upload parsing runs outside the lock. M2 uses single-object writes, manual reconciliation and an unversioned bucket. Ingestion and any version-aware retention policy require their own lifecycle design.

## Local MinIO

Build the local ARM64 image from a fixed MinIO Community source release and pin both Docker base images. Use it for development and verification with loopback-only ports. The production storage choice remains AWS S3 under the project architecture.
