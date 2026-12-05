# Research execution and evidence retention

**Status** Accepted for M5.

M5 exposes synchronous research through an opt-in selector on the existing
workspace query route and through a separate comparative report endpoint.
The existing document Q&A path keeps its request and response behavior.
M6 will extend the run lifecycle with queueing and progress streaming.

A single LangGraph workflow classifies the question, executes validated
financial and SEC document tasks, and checks coverage. The service builds
tables and chart values from Decimal results. The hosted model selects
from server-issued excerpt IDs. It receives only bounded public SEC
passages and cannot set access scope, choose arbitrary tools or supply
financial values. Hosted planning and excerpt selection are opt-in.

The service checks selected company and fiscal-year pairs independently of
document publication versions. PostgreSQL stores a completed run, one report
and its source references in one transaction. Final validation holds the
workspace row lock with no external calls. Preferred global facts are checked
in a fresh database statement and saved with their exact accession and value.

Owners can fetch historical snapshots while their workspace is active,
required pairs remain selected, and cited chunks remain eligible. A rebuild
that removes chunk IDs can make old reports inaccessible. Deleting the
workspace cascades to report metadata and citations. Global public fact
observations are retained. A fresh request can select a later amendment
without changing an older report.
