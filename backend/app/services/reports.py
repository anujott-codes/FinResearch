from collections import defaultdict
from datetime import datetime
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
    FactCitation,
    ReportContent,
    ReportSection,
    ResearchReport,
    ResearchRunResponse,
)
from app.services.calculations import fact_keys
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
        for excerpt in sorted(
            state["documents"].excerpts, key=lambda item: item.target_id
        )
    ]
    used = {ident for value in values.values() for ident in value.citation_ids}
    used.update(excerpt.citation_id for excerpt in excerpts)
    if used != {citation.id for citation in snapshots}:
        raise InvalidResearchOutput
    return ReportContent(
        title="Comparative SEC research report",
        sections=[
            ReportSection(title=title, target_ids=ids)
            for title, ids in (
                ("Financial comparison", [cell.target_id for cell in table]),
                (
                    "Filing evidence",
                    [
                        target.id
                        for target in state["targets"]
                        if target.metric == "document"
                    ],
                ),
            )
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
