from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.answers import AnswerGenerator, ContextPassage
from app.ai.research_intent import conflicting_filters, mentioned_scope
from app.schemas.retrieval import (
    AnswerResponse,
    CanonicalPassage,
    GeneratedAnswer,
    Passage,
    SearchRequest,
)
from app.schemas.workspaces import FISCAL_YEARS
from app.services.retrieval import (
    RetrievalClients,
    check_projection,
    rank_passages,
    read_projection,
)
from app.services.retrieval_errors import RetrievalUnavailable

CONTEXT_BYTES = 6000
INPUT_TOKENS = 8192


def question_scope(request: SearchRequest) -> SearchRequest | None:
    if request.filters.document_type == "uploaded_pdf":
        return request
    companies, years = mentioned_scope(request.query.casefold())
    if years.difference(FISCAL_YEARS) or conflicting_filters(request, companies, years):
        return None
    filters = request.filters.model_copy(
        update={
            "companies": sorted(companies) if companies else request.filters.companies,
            "fiscal_years": sorted(years) if years else request.filters.fiscal_years,
        }
    )
    return request.model_copy(update={"filters": filters})


def build_context(rows: list[CanonicalPassage]) -> list[ContextPassage]:
    context = []
    hashes = set()
    remaining = CONTEXT_BYTES
    for row in rows[:5]:
        passage = row.passage
        size = len(passage.content.encode("utf-8"))
        if row.content_hash not in hashes and size <= remaining:
            hashes.add(row.content_hash)
            remaining -= size
            context.append(
                ContextPassage(
                    passage.evidence_id,
                    passage.ticker,
                    passage.fiscal_year,
                    passage.section,
                    passage.content,
                )
            )
    return context


def validate_answer(
    answer: GeneratedAnswer, context: list[ContextPassage], rows: list[CanonicalPassage]
) -> list[Passage]:
    if answer.status == "insufficient_evidence" and not answer.statements:
        return []
    if answer.status != "answered" or not answer.statements:
        raise RetrievalUnavailable
    supplied = {p.evidence_id: " ".join(p.text.split()) for p in context}
    used = set()
    for statement in answer.statements:
        ids = set()
        for support in statement.supports:
            evidence_id = support.evidence_id
            quote = " ".join(support.quote.split())
            if (
                evidence_id in ids
                or evidence_id not in supplied
                or not quote
                or quote not in supplied[evidence_id]
            ):
                raise RetrievalUnavailable
            ids.add(evidence_id)
        used.update(ids)
    return [row.passage for row in rows if row.passage.evidence_id in used]


async def answer_question(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    request: SearchRequest,
    clients: RetrievalClients,
    generator: AnswerGenerator,
    progress: Callable[[str], Awaitable[None]] | None = None,
    *,
    document_id: UUID | None = None,
) -> AnswerResponse:
    if progress is not None:
        await progress("retrieving")
    scoped = question_scope(request)
    if scoped is None:
        projection = await read_projection(db, owner_id, workspace_id)
        if not clients.settings.document_qa_enabled:
            raise RetrievalUnavailable
        return AnswerResponse(
            status="insufficient_evidence",
            mode=request.mode or clients.settings.retrieval_mode,
            index_version=projection.version,
            citations=[],
            statements=[],
        )
    result = await rank_passages(
        db,
        owner_id,
        workspace_id,
        scoped,
        clients,
        for_answer=True,
        eligible=(lambda passage: passage.document_id == document_id)
        if document_id is not None
        else None,
    )
    context = build_context(result.passages)
    output = GeneratedAnswer(status="insufficient_evidence", statements=[])
    try:
        if context:
            if progress is not None:
                await progress("generating")
            await check_projection(db, owner_id, workspace_id, result.projection)
            count = await generator.count(request.query, context)
            if count > INPUT_TOKENS:
                context.pop()
                if context:
                    await check_projection(
                        db, owner_id, workspace_id, result.projection
                    )
                    count = await generator.count(request.query, context)
            if context and count <= INPUT_TOKENS:
                await check_projection(db, owner_id, workspace_id, result.projection)
                output = await generator.generate(request.query, context)
        if progress is not None:
            await progress("verifying")
        citations = validate_answer(output, context, result.passages)
    except RetrievalUnavailable:
        await check_projection(db, owner_id, workspace_id, result.projection)
        raise
    await check_projection(db, owner_id, workspace_id, result.projection)
    return AnswerResponse(
        mode=result.mode,
        index_version=result.projection.version,
        citations=citations,
        **output.model_dump(),
    )
