# Background research and streaming

**Status** Accepted for M6.

Comparative submission creates a PostgreSQL run before trying to publish to a
dedicated Celery queue. Submission returns a status URL. The worker claims the
current generation for a bounded lease. A separate reconciler republishes
queued runs and recovers expired leases. A visibility timeout and late
acknowledgements permit redelivery. Completion checks the generation and
authorization under the workspace and run locks, verifies canonical evidence
and commits the report, its citations and run completion together. Provider
calls can repeat after process loss. The database allows one report per run.

Admission records the selected pairs. Each attempt reads the current eligible
document projection and preferred facts. The M5 evidence and historical report
visibility rules still apply. An owner can reconnect after a browser disconnect
because the stream only observes execution.

Redis Pub/Sub carries generation-scoped progress hints. SSE loads durable
status on connect and periodically thereafter. Document Q&A can stream progress
and a verified final answer. The report stream delivers a terminal status and
report reference. Both use bearer headers and close at token expiry.

Cache entries are scoped to the authorized workspace. Document keys include the
corpus projection and ranking policy. Financial keys include a separate
PostgreSQL revision advanced in the fact write transaction. Redis failure
falls back to canonical reads. Rate limits use independent control keys and
fail closed on protected admissions when enabled.
