import re
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.telemetry import phase
from app.db.models import (
    Company,
    FinancialFact,
    FinancialRevision,
    Workspace,
    WorkspaceCompany,
)
from app.schemas.research import FactCitation, GapCode, Metric
from app.schemas.workspaces import Ticker
from app.services.cache import Cache, cache_key
from app.services.financial_facts import CONCEPTS, annual_period, preferred_facts
from app.services.research_errors import ResearchUnavailable
from app.services.retrieval_errors import CorpusChanged


@dataclass(frozen=True, order=True)
class FactKey:
    ticker: Ticker
    year: int
    metric: Metric


@dataclass
class FactResults:
    facts: dict[FactKey, FactCitation]
    gaps: dict[FactKey, GapCode]

    def identity(self) -> tuple[dict[FactKey, UUID], dict[FactKey, GapCode]]:
        return {key: fact.fact_id for key, fact in self.facts.items()}, self.gaps


def filing_url(fact: FinancialFact, cik: str) -> str | None:
    url = (
        fact.provenance.get("filing_url") if isinstance(fact.provenance, dict) else None
    )
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    accession = fact.accession_number
    prefix = f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    if (
        parsed.scheme == "https"
        and parsed.netloc == "www.sec.gov"
        and not parsed.query
        and not parsed.fragment
        and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
        and parsed.path.startswith(prefix)
        and re.fullmatch(r"[a-zA-Z0-9_.-]+\.html?", parsed.path[len(prefix) :])
    ):
        return url
    return None


async def get_financial_metrics(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID, keys: set[FactKey]
) -> FactResults:
    if not keys:
        return FactResults({}, {})
    rows = (
        await db.execute(
            select(FinancialFact, Company.ticker, Company.cik)
            .select_from(Workspace)
            .join(WorkspaceCompany, WorkspaceCompany.workspace_id == Workspace.id)
            .join(Company, Company.id == WorkspaceCompany.company_id)
            .join(
                FinancialFact,
                (FinancialFact.company_id == Company.id)
                & (FinancialFact.fiscal_year == WorkspaceCompany.fiscal_year),
            )
            .where(
                Workspace.id == workspace_id,
                Workspace.owner_id == owner_id,
                Workspace.deletion_started_at.is_(None),
                tuple_(
                    Company.ticker, FinancialFact.fiscal_year, FinancialFact.metric
                ).in_([(key.ticker, key.year, key.metric) for key in sorted(keys)]),
            )
            .order_by(FinancialFact.id)
            .limit(2001)
        )
    ).all()
    if len(rows) > 2000:
        raise ResearchUnavailable
    groups: dict[FactKey, list[FinancialFact]] = {}
    urls: dict[UUID, str] = {}
    for fact, ticker, cik in rows:
        start, end = annual_period(ticker, fact.fiscal_year, fact.metric)
        if (
            fact.period_start != start
            or fact.period_end != end
            or fact.taxonomy != "us-gaap"
            or fact.concept not in CONCEPTS[fact.metric]
            or fact.unit != "USD"
            or fact.form not in {"10-K", "10-K/A"}
            or fact.filed_date < end + timedelta(days=1)
            or not fact.value.is_finite()
            or fact.value.adjusted() > 30
            or fact.value.as_tuple().exponent < -12
        ):
            continue
        if url := filing_url(fact, cik):
            groups.setdefault(
                FactKey(ticker, fact.fiscal_year, fact.metric), []
            ).append(fact)
            urls[fact.id] = url

    result = FactResults({}, {})
    for key in sorted(keys):
        coverage = preferred_facts(groups.get(key, []))
        fact = coverage.preferred.get(key.metric)
        if fact is None:
            result.gaps[key] = (
                "conflicting_fact" if coverage.conflicts else "missing_fact"
            )
            continue
        result.facts[key] = FactCitation(
            id=fact.id,
            fact_id=fact.id,
            ticker=key.ticker,
            fiscal_year=key.year,
            metric=key.metric,
            value=format(fact.value, "f"),
            period_start=fact.period_start,
            period_end=fact.period_end,
            taxonomy=fact.taxonomy,
            concept=fact.concept,
            accession=fact.accession_number,
            form=fact.form,
            filed_date=fact.filed_date,
            url=urls[fact.id],
        )
    return result


FACT_PAYLOAD = TypeAdapter(
    tuple[list[tuple[FactKey, FactCitation]], list[tuple[FactKey, GapCode]]]
)


async def lookup_facts(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    keys: set[FactKey],
    expected_pairs: frozenset,
    cache: Cache | None,
) -> FactResults:
    if cache is None or not keys:
        with phase("financial_lookup"):
            return await get_financial_metrics(db, owner_id, workspace_id, keys)

    async def scope_revision():
        rows = (
            await db.execute(
                select(
                    Company.ticker,
                    WorkspaceCompany.fiscal_year,
                    select(FinancialRevision.revision)
                    .where(FinancialRevision.id == 1)
                    .scalar_subquery(),
                )
                .select_from(Workspace)
                .outerjoin(
                    WorkspaceCompany, WorkspaceCompany.workspace_id == Workspace.id
                )
                .outerjoin(Company, Company.id == WorkspaceCompany.company_id)
                .where(
                    Workspace.id == workspace_id,
                    Workspace.owner_id == owner_id,
                    Workspace.deletion_started_at.is_(None),
                )
            )
        ).all()
        if (
            not rows
            or frozenset((row.ticker, row.fiscal_year) for row in rows if row.ticker)
            != expected_pairs
        ):
            raise CorpusChanged
        return rows[0][2]

    revision = await scope_revision()
    key = cache_key(
        "facts",
        owner_id,
        workspace_id,
        sorted(expected_pairs),
        [(item.ticker, item.year, item.metric) for item in sorted(keys)],
        revision,
    )
    payload = await cache.get(key, FACT_PAYLOAD)
    if payload is not None:
        facts, gaps = map(dict, payload)
        if (
            set(facts) | set(gaps) == keys
            and not set(facts) & set(gaps)
            and all(
                (fact.ticker, fact.fiscal_year, fact.metric)
                == (item.ticker, item.year, item.metric)
                for item, fact in facts.items()
            )
            and revision == await scope_revision()
        ):
            return FactResults(facts, gaps)
    with phase("financial_lookup"):
        result = await get_financial_metrics(db, owner_id, workspace_id, keys)
    if revision == await scope_revision():
        await cache.put(
            key,
            FACT_PAYLOAD,
            (list(result.facts.items()), list(result.gaps.items())),
            3600,
        )
    else:
        with phase("financial_lookup"):
            result = await get_financial_metrics(db, owner_id, workspace_id, keys)
        await scope_revision()
    return result
