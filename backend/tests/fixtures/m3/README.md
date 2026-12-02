# EDGAR fixture corpus

The manifest links each official 10-K and records its fiscal period, accession,
filing date, and consolidated statement values converted from USD millions to
USD. The HTML files are compact reconstructions of those statements with
synthetic markup for parser coverage. Their SHA-256 values identify the exact
fixture bytes served by the mock transport. They differ from the full SEC archive
files, which the production worker downloads and stores directly.

The Company Facts and submissions files are reduced test representations of
the recorded periods and filings. They include two comparative observations
from the actual FY2024 filings. Unit tests construct explicitly synthetic
amendment, conflict, and missing-value cases.
