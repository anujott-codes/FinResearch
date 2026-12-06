from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import FinancialFact, FinancialRevision
from app.services.sec import FISCAL_END, Filing, companyfacts_url

CONCEPTS = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ),
    "net_income": ("NetIncomeLoss",),
    "operating_income": ("OperatingIncomeLoss",),
    "total_assets": ("Assets",),
    "total_liabilities": ("Liabilities",),
}
INSTANT = {"total_assets", "total_liabilities"}


def annual_period(ticker: str, year: int, metric: str) -> tuple[date | None, date]:
    prior, end = FISCAL_END[ticker][year - 2022 : year - 2020]
    return (None if metric in INSTANT else prior + timedelta(days=1)), end


def normalize(
    company_id: UUID,
    ticker: str,
    year: int,
    concepts: dict,
    filings: dict[str, Filing],
) -> list[dict]:
    normalized = {}
    for metric, names in CONCEPTS.items():
        expected_start, end = annual_period(ticker, year, metric)
        for concept in names:
            item = concepts.get(concept, {})
            units = item.get("units", {}) if isinstance(item, dict) else {}
            observations = units.get("USD", []) if isinstance(units, dict) else []
            if not isinstance(observations, list):
                continue
            for row in observations:
                if not isinstance(row, dict) or not isinstance(row.get("accn"), str):
                    continue
                filing = filings.get(row["accn"])
                value = row.get("val")
                if (
                    filing is None
                    or row.get("form") != filing.form
                    or row.get("filed") != filing.filed_date.isoformat()
                    or filing.report_date < end
                    or row.get("end") != end.isoformat()
                    or row.get("start")
                    != (expected_start.isoformat() if expected_start else None)
                    or type(value) not in (int, Decimal)
                ):
                    continue
                exact = Decimal(value)
                if (
                    not exact.is_finite()
                    or exact.adjusted() > 30
                    or exact.as_tuple().exponent < -12
                ):
                    continue
                normalized[metric, concept, filing.accession, exact] = {
                    "company_id": company_id,
                    "metric": metric,
                    "taxonomy": "us-gaap",
                    "concept": concept,
                    "unit": "USD",
                    "value": exact,
                    "period_start": expected_start,
                    "period_end": end,
                    "fiscal_year": year,
                    "accession_number": filing.accession,
                    "form": filing.form,
                    "filed_date": filing.filed_date,
                    "provenance": {
                        "company_facts_url": companyfacts_url(filing.cik),
                        "filing_url": filing.url,
                        "report_date": filing.report_date.isoformat(),
                    },
                }
    return [normalized[key] for key in sorted(normalized)]


@dataclass(frozen=True)
class FactCoverage:
    preferred: dict[str, FinancialFact]
    missing: list[str]
    conflicts: list[str]


def preferred_facts(observations: Iterable[FinancialFact]) -> FactCoverage:
    groups = defaultdict(list)
    for fact in observations:
        groups[
            fact.metric,
            fact.concept,
            fact.accession_number,
            fact.unit,
            fact.period_start,
            fact.period_end,
        ].append(fact)
    candidates = defaultdict(list)
    conflicts = set()
    for group in groups.values():
        fact = group[0]
        if len({item.value for item in group}) > 1:
            conflicts.add(f"{fact.metric}:{fact.concept}:{fact.accession_number}")
        else:
            candidates[fact.metric].append(fact)
    preferred = {
        metric: min(
            facts,
            key=lambda f: (
                -f.filed_date.toordinal(),
                CONCEPTS[metric].index(f.concept),
                f.accession_number,
            ),
        )
        for metric, facts in candidates.items()
        if metric in CONCEPTS
    }
    return FactCoverage(
        preferred, [m for m in CONCEPTS if m not in preferred], sorted(conflicts)
    )


async def persist_facts(
    db: AsyncSession, company_id: UUID, year: int, observations: list[dict]
) -> FactCoverage:
    changed = False
    for start in range(0, len(observations), 250):
        rows = await db.scalars(
            insert(FinancialFact)
            .values(observations[start : start + 250])
            .on_conflict_do_nothing(constraint="uq_financial_facts_observation")
            .returning(FinancialFact.id)
        )
        changed = bool(rows.first()) or changed
    if changed:
        await db.execute(
            update(FinancialRevision)
            .where(FinancialRevision.id == 1)
            .values(revision=FinancialRevision.revision + 1)
        )
    rows = await db.scalars(
        select(FinancialFact).where(
            FinancialFact.company_id == company_id, FinancialFact.fiscal_year == year
        )
    )
    return preferred_facts(rows)
