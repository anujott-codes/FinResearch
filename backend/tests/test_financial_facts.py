import json
from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

from m3_support import FIXTURES, MANIFEST

from app.db.models import FinancialFact
from app.services.financial_facts import CONCEPTS, normalize, preferred_facts
from app.services.sec import filing_rows, original_filing


def source_inputs(ticker, cik):
    key = ticker.lower()
    submissions = json.loads((FIXTURES / f"{key}-submissions.json").read_bytes())
    concepts = json.loads((FIXTURES / f"{key}-companyfacts.json").read_bytes())[
        "facts"
    ]["us-gaap"]
    return filing_rows(cik, submissions["filings"]["recent"]), concepts


def test_all_source_backed_metric_values_and_filing_identity():
    checked = 0
    for row in MANIFEST:
        ticker, year, cik = row["ticker"], row["year"], row["cik"]
        filings, concepts = source_inputs(ticker, cik)
        filing = original_filing(filings, ticker, year)
        assert filing.url == row["url"]
        reading = normalize(uuid4(), ticker, year, concepts, filings)
        coverage = preferred_facts(FinancialFact(**item) for item in reading)
        assert not coverage.missing
        assert {name: fact.value for name, fact in coverage.preferred.items()} == row[
            "values_usd"
        ]
        for metric, fact in coverage.preferred.items():
            source = row.get("preferred_accessions", {}).get(metric, row["accession"])
            assert fact.accession_number == source
            assert fact.provenance["filing_url"] == filings[source].url
            assert isinstance(fact.value, Decimal)
            checked += 1
    assert checked == 30


def test_amendment_conflict_bad_observations_and_missing_coverage():
    filings, concepts = source_inputs("AAPL", "0000320193")
    original = filings["0000320193-24-000123"]
    amendment = replace(
        original,
        accession="0000320193-24-000124",
        form="10-K/A",
        filed_date=date(2024, 12, 1),
    )
    filings[amendment.accession] = amendment
    revenue = CONCEPTS["revenue"][0]
    rows = concepts[revenue]["units"]["USD"]
    observation = deepcopy(
        next(row for row in rows if row["accn"] == original.accession)
    )
    observed = {
        **observation,
        "accn": amendment.accession,
        "form": amendment.form,
        "filed": amendment.filed_date.isoformat(),
        "val": Decimal("391035000000.125"),
    }
    rows.extend(
        [
            observed,
            observed,
            {**observed, "start": "2024-09-01"},
            {**observed, "end": "2024-09-29"},
            {**observed, "filed": "2024-11-01"},
            {**observed, "form": "10-Q"},
            {**observed, "accn": "unknown"},
            {**observed, "val": Decimal("NaN")},
        ]
    )
    concepts["Liabilities"]["units"]["JPY"] = concepts["Liabilities"]["units"].pop(
        "USD"
    )

    def preferred():
        return preferred_facts(
            FinancialFact(**item)
            for item in normalize(uuid4(), "AAPL", 2024, concepts, filings)
        )

    coverage = preferred()
    assert coverage.preferred["revenue"].value == Decimal("391035000000.125")
    assert coverage.preferred["revenue"].accession_number == amendment.accession
    assert coverage.missing == ["total_liabilities"]
    rows.append({**observed, "val": 5})
    coverage = preferred()
    assert coverage.preferred["revenue"].accession_number == original.accession
    assert len(coverage.conflicts) == 1
