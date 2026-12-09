from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import and_, cast, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.research_graph import ResearchRuntime, ResearchState
from app.db.models import (
    Company,
    Document,
    DocumentChunk,
    Report,
    ReportCitation,
    ResearchRun,
    Workspace,
    WorkspaceCompany,
)
from app.schemas.research import (
    ChartSeries,
    ChunkCitation,
    Citation,
    ComparisonCell,
    Excerpt,
    FactCitation,
    FinancialValue,
    ReportContent,
    ReportFinding,
    ReportSection,
    ResearchReport,
    ResearchRunResponse,
    Target,
)
from app.services.calculations import CALCULATION_CONTEXT, fact_keys
from app.services.financial_facts import CONCEPTS
from app.services.ingestion_jobs import published_document
from app.services.research_errors import InvalidResearchOutput, ResearchNotFound

CITATION_SCHEMA = TypeAdapter(Citation)


def saved_report_visible():
    """Apply current workspace scope and publication rules to a joined report."""
    selected_pairs = (
        select(
            func.coalesce(
                func.jsonb_agg(
                    func.jsonb_build_array(Company.ticker, WorkspaceCompany.fiscal_year)
                ),
                cast(literal("[]"), JSONB),
            )
        )
        .select_from(WorkspaceCompany)
        .join(Company, Company.id == WorkspaceCompany.company_id)
        .where(WorkspaceCompany.workspace_id == ResearchRun.workspace_id)
        .correlate(ResearchRun)
        .scalar_subquery()
    )
    published_chunk = (
        select(DocumentChunk.id)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            DocumentChunk.id == ReportCitation.chunk_id,
            Document.workspace_id == ResearchRun.workspace_id,
            Document.document_type == "sec_10k",
            published_document(),
            DocumentChunk.configuration == Document.published_config,
        )
        .correlate(ReportCitation, ResearchRun)
        .exists()
    )
    invalid_citation = (
        select(ReportCitation.id)
        .where(
            ReportCitation.report_id == Report.id,
            ReportCitation.evidence_type == "chunk",
            ~published_chunk,
        )
        .correlate(Report, ResearchRun)
        .exists()
    )
    return and_(
        cast(selected_pairs, JSONB).contains(ResearchRun.authorized_pairs),
        ~invalid_citation,
    )


def references(state: ResearchState) -> list[Citation]:
    pool = {fact.id: fact for fact in state["facts"].facts.values()}
    pool.update(state["documents"].citations)
    used = dict.fromkeys(
        [ident for value in state["values"] for ident in value.citation_ids]
        + [excerpt.citation_id for excerpt in state["documents"].excerpts]
    )
    if not used.keys() <= pool.keys():
        raise InvalidResearchOutput
    return [pool[ident] for ident in used]


def parts(state: ResearchState):
    targets = {target.id: target for target in state["targets"]}
    return (
        [
            value
            for value in state["values"]
            if targets[value.target_id].metric in CONCEPTS
        ],
        [
            value
            for value in state["values"]
            if targets[value.target_id].metric not in CONCEPTS
        ],
    )


METRIC_LABELS = {
    "revenue": "revenue",
    "net_income": "net income",
    "operating_income": "operating income",
    "total_assets": "total assets",
    "total_liabilities": "total liabilities",
    "revenue_yoy": "year-over-year revenue growth",
    "net_profit_margin": "net profit margin",
    "operating_margin": "operating margin",
    "revenue_cagr": "revenue CAGR",
}


def report_findings(
    state: ResearchState,
    targets: list[Target],
    values: dict[int, FinancialValue],
    excerpts: list[Excerpt],
) -> list[ReportFinding]:
    findings = []
    by_key = {
        (target.metric, target.year, target.ticker): values[target.id]
        for target in targets
        if target.id in values
    }
    tickers = sorted({target.ticker for target in targets})
    years = sorted({target.year for target in targets})
    metrics = dict.fromkeys(
        target.metric for target in targets if target.metric != "document"
    )

    def add(section, text, *sources):
        findings.append(
            ReportFinding(
                section=section,
                text=text,
                target_ids=list(dict.fromkeys(source.target_id for source in sources)),
                citation_ids=list(
                    dict.fromkeys(
                        citation
                        for source in sources
                        for citation in (
                            [source.citation_id]
                            if isinstance(source, Excerpt)
                            else source.citation_ids
                        )
                    )
                ),
            )
        )

    with localcontext(CALCULATION_CONTEXT):
        for metric in metrics:
            label = METRIC_LABELS[metric]
            latest = years[-1]
            same_year = [by_key.get((metric, latest, ticker)) for ticker in tickers]
            if len(tickers) == 2 and (left := same_year[0]) and (right := same_year[1]):
                delta = Decimal(left.value) - Decimal(right.value)
                section = (
                    "Growth and profitability"
                    if left.unit == "percent"
                    else "Executive summary"
                    if metric == "revenue"
                    else "Comparative findings"
                )
                if not delta:
                    text = f"{tickers[0]} and {tickers[1]} reported equal {label} in FY{latest}."
                else:
                    higher, lower = tickers if delta > 0 else reversed(tickers)
                    amount = (
                        f"{abs(delta):,.4f} percentage points"
                        if left.unit == "percent"
                        else f"{abs(delta):,f} USD"
                    )
                    text = f"{higher} led {lower} in {label} by {amount} in FY{latest}."
                add(section, text, left, right)
            if len(years) > 1 and metric != "revenue_cagr":
                for ticker in tickers:
                    start = by_key.get((metric, years[0], ticker))
                    end = by_key.get((metric, latest, ticker))
                    if not start or not end:
                        continue
                    first, last = Decimal(start.value), Decimal(end.value)
                    if first == last:
                        text = f"{ticker} {label} ended FY{latest} at the same level as FY{years[0]}."
                    else:
                        direction = "rose" if last > first else "fell"
                        suffix = "%" if end.unit == "percent" else " USD"
                        text = (
                            f"{ticker} {label} {direction} from {first:,f}{suffix} "
                            f"in FY{years[0]} to {last:,f}{suffix} in FY{latest}."
                        )
                    add("Multi-year trends", text, start, end)

    by_id = {target.id: target for target in targets}
    for claim in state.get("narrative", []):
        sources = [excerpts[ident - 1] for ident in claim.excerpt_ids]
        scopes = sorted(
            {
                (by_id[item.target_id].ticker, by_id[item.target_id].year)
                for item in sources
            }
        )
        topic = by_id[sources[0].target_id].document_topic
        scope_label = " and ".join(f"{ticker} FY{year}" for ticker, year in scopes)
        add(
            "Business risks" if topic == "risk" else "Business performance",
            f"{scope_label}. {claim.text}",
            *sources,
        )
    return findings


def build_report(state: ResearchState) -> tuple[ReportContent, list[Citation]]:
    citations = references(state)
    remapped = {citation.id: uuid4() for citation in citations}
    snapshots = [
        citation.model_copy(update={"id": remapped[citation.id]})
        for citation in citations
    ]
    facts, calculations = parts(state)
    facts = [
        value.model_copy(
            update={"citation_ids": [remapped[ident] for ident in value.citation_ids]}
        )
        for value in facts
    ]
    calculations = [
        value.model_copy(
            update={"citation_ids": [remapped[ident] for ident in value.citation_ids]}
        )
        for value in calculations
    ]
    values = {value.target_id: value for value in facts + calculations}
    gaps = sorted(
        state["financial_gaps"] + state["documents"].gaps, key=lambda gap: gap.target_id
    )
    missing = {gap.target_id for gap in gaps}
    table, series = [], defaultdict(list)
    for target in state["targets"]:
        if target.metric == "document":
            continue
        cell = ComparisonCell(
            target_id=target.id,
            value=values.get(target.id),
            gap_target_id=target.id if target.id in missing else None,
        )
        if (cell.value is None) == (cell.gap_target_id is None):
            raise InvalidResearchOutput
        table.append(cell)
        series[target.ticker, target.metric].append(cell)
    excerpts = [
        excerpt.model_copy(update={"citation_id": remapped[excerpt.citation_id]})
        for excerpt in state["documents"].excerpts
    ]
    used = {ident for value in values.values() for ident in value.citation_ids}
    used.update(excerpt.citation_id for excerpt in excerpts)
    if used != {citation.id for citation in snapshots}:
        raise InvalidResearchOutput
    targets = state["targets"]
    findings = report_findings(state, targets, values, excerpts)
    numeric = [target.id for target in targets if target.metric != "document"]
    sections = [
        ("Executive summary", [target.id for target in targets]),
        ("Financial comparison", numeric),
        (
            "Growth and profitability",
            [
                target.id
                for target in targets
                if target.metric
                in {
                    "revenue_yoy",
                    "net_profit_margin",
                    "operating_margin",
                    "revenue_cagr",
                }
            ],
        ),
        (
            "Multi-year trends",
            numeric if len({target.year for target in targets}) > 1 else [],
        ),
        (
            "Business performance",
            [target.id for target in targets if target.document_topic == "business"],
        ),
        (
            "Business risks",
            [target.id for target in targets if target.document_topic == "risk"],
        ),
        (
            "Filing evidence",
            [
                target.id
                for target in targets
                if target.metric == "document" and not target.document_topic
            ],
        ),
        (
            "Comparative findings",
            [
                ident
                for finding in findings
                if finding.section == "Comparative findings"
                for ident in finding.target_ids
            ],
        ),
    ]
    companies = " and ".join(sorted({target.ticker for target in targets}))
    fiscal_years = sorted(
        {target.year for target in targets}
        | {target.start_year for target in targets if target.start_year is not None}
    )
    period = " and ".join(f"FY{year}" for year in fiscal_years)
    if (
        len(fiscal_years) == fiscal_years[-1] - fiscal_years[0] + 1
        and len(fiscal_years) > 1
    ):
        period = f"FY{fiscal_years[0]}–FY{fiscal_years[-1]}"
    return ReportContent(
        title=f"{companies} · {period}",
        sections=[
            ReportSection(title=title, target_ids=list(dict.fromkeys(ids)))
            for title, ids in sections
            if ids
        ],
        targets=state["targets"],
        facts=facts,
        calculations=calculations,
        comparison=table,
        excerpts=excerpts,
        chart_series=[
            ChartSeries(
                ticker=ticker,
                metric=metric,
                unit="USD" if metric in CONCEPTS else "percent",
                points=cells,
            )
            for (ticker, metric), cells in series.items()
        ],
        gaps=gaps,
        findings=findings,
    ), snapshots


def run_response(run: ResearchRun, report_id: UUID) -> ResearchRunResponse:
    return ResearchRunResponse(
        run_id=run.id,
        workspace_id=run.workspace_id,
        status=run.status,
        outcome=run.outcome,
        report_id=report_id,
        created_at=run.created_at,
        completed_at=run.completed_at,
    )


async def insert_report(
    db: AsyncSession,
    context: ResearchRuntime,
    state: ResearchState,
    content: ReportContent,
    citations: list[Citation],
    run: ResearchRun,
    completed: datetime,
) -> ResearchRunResponse:
    wanted = {(target.ticker, target.year) for target in state["targets"]}
    wanted.update(
        (key.ticker, key.year)
        for target in state["targets"]
        if (target.ticker, target.year) in context.scope.pairs
        for key in fact_keys(target)
    )
    run.authorized_pairs = [list(pair) for pair in sorted(wanted & context.scope.pairs)]
    run.outcome = state["outcome"]
    run.status = "completed"
    run.completed_at = run.finished_at = completed
    run.lease_until = None
    report = Report(
        id=uuid4(),
        research_run_id=run.id,
        schema_version=1,
        structured_content=content.model_dump(mode="json"),
    )
    db.add(report)
    await db.flush()
    for citation in citations:
        db.add(
            ReportCitation(
                id=citation.id,
                report_id=report.id,
                evidence_type=citation.kind,
                financial_fact_id=citation.fact_id
                if isinstance(citation, FactCitation)
                else None,
                chunk_id=citation.chunk_id
                if isinstance(citation, ChunkCitation)
                else None,
                source_snapshot=citation.model_dump(mode="json"),
            )
        )
    await db.flush()
    return run_response(run, report.id)


async def read_saved(
    db: AsyncSession,
    owner_id: UUID,
    resource_id: UUID,
    *,
    by_report: bool,
) -> ResearchReport:
    match = Report.id == resource_id if by_report else ResearchRun.id == resource_id
    rows = (
        await db.execute(
            select(ResearchRun, Report, ReportCitation)
            .select_from(ResearchRun)
            .join(Workspace, Workspace.id == ResearchRun.workspace_id)
            .join(Report, Report.research_run_id == ResearchRun.id)
            .outerjoin(ReportCitation, ReportCitation.report_id == Report.id)
            .where(
                match,
                Workspace.owner_id == owner_id,
                Workspace.deletion_started_at.is_(None),
                saved_report_visible(),
            )
        )
    ).all()
    if not rows:
        raise ResearchNotFound
    run, report = rows[0][:2]
    saved = {
        citation.id: CITATION_SCHEMA.validate_python(citation.source_snapshot)
        for _, _, citation in rows
        if citation is not None
    }
    content = ReportContent.model_validate(report.structured_content)
    reference_order = dict.fromkeys(
        [
            ident
            for cell in content.comparison
            if cell.value
            for ident in cell.value.citation_ids
        ]
        + [excerpt.citation_id for excerpt in content.excerpts]
    )
    return ResearchReport(
        **run_response(run, report.id).model_dump(),
        report_created_at=report.created_at,
        report=content,
        citations=[saved[ident] for ident in reference_order],
    )
