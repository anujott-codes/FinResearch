# Ingestion jobs and index publication

**Status** Accepted for M3.

PostgreSQL owns jobs, original-document metadata, fact observations, canonical
chunks, and eligibility. Redis delivers job IDs and caches open SEC responses.
Chroma holds a projection of chunks for one workspace. A Celery task has a
bounded database claim identified by its attempt token. Duplicate deliveries
either claim a due job or leave existing work alone. Explicit restart of a
failed job advances its dispatch generation. The reconciler deals with the gap
between committing a job and getting broker acknowledgement.

Object keys and possible collection writes are recorded before external
mutations. Each bounded mutation holds the workspace row lock and checks the
claim and scope. Parsing, external reads of public SEC data, and embedding run
outside that lock. PostgreSQL makes the index eligible after every vector batch
has been acknowledged. Exact canonical chunk IDs permit safe retries and
rebuilds. The collection's server-issued ID detects replacement before another
job adds documents to an incomplete projection. A worker crash or transport
timeout can leave a remote write in flight. The operator runbook covers
quiescing and reconciling those writes before declaring cleanup finished.

Changing scope while work is queued or processing returns 409. The owner can
reselect a completed filing without downloading or embedding it again. Reads
and corpus eligibility use the current scope. Workspace deletion retains its
marker until the collection and originals have been removed. Public financial
observations remain available for other workspaces.

The Documents API returns durable job summaries for selected SEC targets and
the current page of private PDFs. The browser can show SEC progress before an
original is stored and recover progress after a reload by polling that list.

Private PDF deletion commits a document-level marker under the workspace
lock, cancels the durable ingestion job, and advances the corpus version if
the PDF was published. Retrieval excludes the document as soon as this
transaction commits. Cleanup uses the Chroma collection ID and filters by
document ID so it can remove partial projections without touching other
documents. The marker survives failed cleanup until the original, vectors,
and canonical database records have been removed. The owner can retry from
the Documents page, and operators can retry through ingestion reconciliation.

M3 uses Gemini Embedding 2 at 768 dimensions with text input for filings and
PDFs. The private-PDF setting is off by default. An operator enabling it
attests to a billing-enabled Gemini project and permission to send the chosen
document text. Routine tests replace external provider calls. The model,
dimension, input format and parser/chunker versions determine the projection
identity. An intentional configuration change requires a projection rebuild.
