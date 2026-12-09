# ADR 0006 — Workspace research chat

## Status

Accepted

## Decision

Use the workspace UUID as the conversation ID. PostgreSQL stores one
conversation per workspace and an ordered turn for each client message UUID.
Each turn holds the original user message and either its inline response, a
processing deadline, or a reference to a research run in the same workspace.
Deleting a workspace cascades to its conversation and turns.

The chat router uses explicit scope, up to six recent eligible turns, and
workspace selections. It asks when a single company, year, metric, or source
cannot be resolved. Common questions route locally. The structured Gemini
fallback receives the current user message plus routing metadata. Financial
arithmetic and evidence validation stay inside the existing research
pipelines. Company- or year-specific document questions use SEC evidence.
General questions can search any eligible sources under the existing retrieval
and private-PDF settings.

Inline processing holds the workspace lock only for short database
transactions. A browser can retrieve the turn while the request is in flight.
If inline work is interrupted and its processing deadline passes, a new
message UUID can retry it. Report admission commits the turn and run together
before publishing the Celery task. The existing reconciler recovers
unpublished tasks. History projects live run status and saved reports from
their authoritative records, and the existing run SSE endpoint serves progress.

History reads check current access to sources. A private PDF's deletion marker
clears dependent assistant payloads inside the deletion transaction. User
messages remain part of the conversation. PDF citations retain the locator
and validated support quotes without storing the whole retrieved passage.
