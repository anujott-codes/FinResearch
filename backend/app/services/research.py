from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.research_graph import (
    ResearchRuntime,
    ResearchState,
    financial_results,
    run_graph,
)
from app.ai.research_intent import clarification
from app.schemas.research import (
    FinancialAnswer,
    QualitativeAnswer,
    ResearchAnswer,
)
from app.schemas.retrieval import SearchRequest
from app.services.financial_lookup import get_financial_metrics
from app.services.reports import parts, references
from app.services.research_errors import InvalidResearchOutput, ResearchRouteMismatch
from app.services.research_evidence import check_scope, normalized_text
from app.services.retrieval import get_document_source
from app.services.retrieval_errors import CorpusChanged, EvidenceNotFound


async def verify_result(
    db: AsyncSession, context: ResearchRuntime, state: ResearchState
) -> None:
    documents = state["documents"]
    scope = context.scope
    await check_scope(
        db,
        scope,
        documents=any(target.metric == "document" for target in state["targets"]),
    )
    current = await get_financial_metrics(
        db, scope.owner_id, scope.workspace_id, state["fact_keys"]
    )
    if current != state["facts"]:
        raise CorpusChanged
    if financial_results(context, state["targets"], current) != (
        state["values"],
        state["financial_gaps"],
    ):
        raise InvalidResearchOutput
    canonical = {}
    for citation_id, citation in documents.citations.items():
        try:
            passage = await get_document_source(
                db, scope.owner_id, scope.workspace_id, citation.chunk_id
            )
        except EvidenceNotFound:
            raise CorpusChanged from None
        if passage.document_type != "sec_10k" or (
            passage.document_id,
            passage.ticker,
            passage.fiscal_year,
            passage.section,
            passage.source.url,
            passage.source.anchor,
        ) != (
            citation.document_id,
            citation.ticker,
            citation.fiscal_year,
            citation.section,
            citation.url,
            citation.anchor,
        ):
            raise CorpusChanged
        canonical[citation_id] = normalized_text(passage.content)
    for excerpt in documents.excerpts:
        if normalized_text(excerpt.text) not in canonical.get(excerpt.citation_id, ""):
            raise CorpusChanged
    # A read-only response can race with an edit while canonical rows are checked.
    await check_scope(
        db,
        scope,
        documents=any(target.metric == "document" for target in state["targets"]),
    )


async def execute_research(
    request: SearchRequest,
    context: ResearchRuntime,
) -> ResearchAnswer:
    if "\x00" in request.query:
        raise ResearchRouteMismatch("invalid_query")
    state = await run_graph(request, context)
    plan = state["plan"]
    if plan.intent == "clarification":
        async with context.sessions() as db:
            await check_scope(db, context.scope, documents=False)
        return clarification(plan.clarification or "clarify_scope")
    async with context.sessions() as db:
        await verify_result(db, context, state)
    common = {
        "outcome": state["outcome"],
        "targets": state["targets"],
        "gaps": sorted(
            state["financial_gaps"] + state["documents"].gaps,
            key=lambda gap: gap.target_id,
        ),
        "citations": references(state),
    }
    if plan.intent == "financial":
        facts, calculations = parts(state)
        return FinancialAnswer(**common, facts=facts, calculations=calculations)
    return QualitativeAnswer(
        **common,
        index_version=context.scope.projection.version,
        excerpts=sorted(
            state["documents"].excerpts, key=lambda excerpt: excerpt.target_id
        ),
    )
