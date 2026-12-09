from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import quote, urldefrag
from uuid import UUID

import httpx
from pydantic import TypeAdapter
from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.answers import AnswerGenerator, GeminiAnswerGenerator
from app.ai.embeddings import GeminiEmbedder, QueryEmbedder, check_vectors
from app.ai.indexing import ChromaIndex
from app.ai.reranking import RERANK_MODEL, FlashRankReranker, Reranker
from app.ai.retrieval import CANDIDATES, MAX_CHUNKS, RankingRuntime, bm25, fuse
from app.core.config import RetrievalSettings
from app.core.telemetry import phase
from app.db.models import Company, Document, DocumentChunk, Workspace
from app.schemas.retrieval import (
    CanonicalPassage,
    Filters,
    Mode,
    Passage,
    PassageSource,
    SearchRequest,
    SearchResponse,
)
from app.services.cache import Cache, cache_key
from app.services.ingestion_errors import IngestionError
from app.services.ingestion_jobs import published_document
from app.services.retrieval_errors import (
    CorpusChanged,
    CorpusTooLarge,
    EvidenceNotFound,
    RetrievalUnavailable,
)
from app.services.workspaces import WorkspaceNotFound


@dataclass(frozen=True)
class Projection:
    version: int
    identity: str | None
    collection_id: UUID | None


@dataclass(frozen=True)
class RetrievalClients:
    settings: RetrievalSettings
    embedder: QueryEmbedder
    index: ChromaIndex
    runtime: RankingRuntime
    reranker: Reranker
    cache: Cache | None = None


@dataclass(frozen=True)
class RetrievalResources:
    clients: RetrievalClients
    generator: AnswerGenerator


@asynccontextmanager
async def retrieval_resources(
    settings: RetrievalSettings,
    cache: Cache | None = None,
) -> AsyncIterator[RetrievalResources]:
    async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
        key = settings.gemini_api_key.get_secret_value()
        yield RetrievalResources(
            RetrievalClients(
                settings=settings,
                embedder=GeminiEmbedder(http, key),
                index=ChromaIndex(http, settings.chroma_url),
                runtime=RankingRuntime(),
                reranker=FlashRankReranker(settings.retrieval_reranker_cache_dir),
                cache=cache,
            ),
            GeminiAnswerGenerator(http, key, settings.document_qa_model),
        )


@dataclass(frozen=True)
class RankedPassages:
    projection: Projection
    mode: Mode
    passages: list[CanonicalPassage]


def _owned(owner_id: UUID, workspace_id: UUID):
    return (
        Workspace.id == workspace_id,
        Workspace.owner_id == owner_id,
        Workspace.deletion_started_at.is_(None),
    )


def _projection_columns():
    return (
        Workspace.index_version,
        Workspace.vector_config,
        Workspace.vector_collection_id,
    )


async def read_projection(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID
) -> Projection:
    row = (
        await db.execute(
            select(*_projection_columns()).where(*_owned(owner_id, workspace_id))
        )
    ).one_or_none()
    await db.rollback()
    if row is None:
        raise WorkspaceNotFound
    return Projection(*row)


async def check_projection(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID, expected: Projection
) -> None:
    if await read_projection(db, owner_id, workspace_id) != expected:
        raise CorpusChanged


def _canonical_select():
    return (
        select(
            DocumentChunk.id.label("evidence_id"),
            Document.id.label("document_id"),
            Document.document_type,
            Company.ticker,
            Document.fiscal_year,
            DocumentChunk.section,
            DocumentChunk.content,
            DocumentChunk.content_hash,
            DocumentChunk.locator,
            Document.source_url,
            Document.filename,
        )
        .select_from(DocumentChunk)
        .join(Document, Document.id == DocumentChunk.document_id)
        .outerjoin(Company, Document.company_id == Company.id)
        .where(
            published_document(),
            DocumentChunk.configuration == Document.published_config,
        )
    )


def _passage(row) -> CanonicalPassage:
    if row.document_type == "sec_10k":
        anchor = row.locator.get("anchor")
        url = urldefrag(row.source_url).url
        source = PassageSource(
            url=f"{url}#{quote(anchor, safe='')}" if anchor else url, anchor=anchor
        )
    else:
        source = PassageSource(filename=row.filename, page=row.locator.get("page"))
    return CanonicalPassage(
        Passage(
            evidence_id=row.evidence_id,
            document_id=row.document_id,
            document_type=row.document_type,
            ticker=row.ticker,
            fiscal_year=row.fiscal_year,
            section=row.section,
            content=row.content,
            source=source,
        ),
        row.content_hash,
    )


async def get_document_source(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID, evidence_id: UUID
) -> Passage:
    row = (
        await db.execute(
            _canonical_select()
            .join(Workspace, Workspace.id == Document.workspace_id)
            .where(*_owned(owner_id, workspace_id), DocumentChunk.id == evidence_id)
        )
    ).one_or_none()
    if row is None:
        raise EvidenceNotFound
    return _passage(row).passage


async def visible_evidence_ids(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID, evidence_ids: set[UUID]
) -> set[UUID]:
    if not evidence_ids:
        return set()
    query = (
        _canonical_select()
        .join(Workspace, Workspace.id == Document.workspace_id)
        .where(*_owned(owner_id, workspace_id), DocumentChunk.id.in_(evidence_ids))
        .with_only_columns(DocumentChunk.id)
    )
    return set(await db.scalars(query))


async def _snapshot(db: AsyncSession, owner_id: UUID, workspace_id: UUID):
    authorized = (
        select(*_projection_columns(), Workspace.id)
        .where(*_owned(owner_id, workspace_id))
        .cte()
    )
    chunks = (
        _canonical_select()
        .where(Document.workspace_id == authorized.c.id)
        .order_by(DocumentChunk.id)
        .limit(MAX_CHUNKS + 1)
        .lateral()
    )
    rows = (
        await db.execute(
            select(authorized, chunks).select_from(authorized.outerjoin(chunks, true()))
        )
    ).all()
    await db.rollback()
    if not rows:
        raise WorkspaceNotFound
    if len(rows) > MAX_CHUNKS:
        raise CorpusTooLarge
    return Projection(*rows[0][:3]), tuple(
        _passage(row) for row in rows if row.evidence_id is not None
    )


def _matches(passage: Passage, filters: Filters, allow_private: bool) -> bool:
    return (
        (allow_private or passage.document_type != "uploaded_pdf")
        and (filters.companies is None or passage.ticker in filters.companies)
        and (
            filters.fiscal_years is None or passage.fiscal_year in filters.fiscal_years
        )
        and (
            filters.document_type is None
            or passage.document_type == filters.document_type
        )
        and (
            filters.section is None
            or (passage.section or "").casefold() == filters.section
        )
    )


async def _rows(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    projection: Projection,
    runtime: RankingRuntime,
    mode: Mode,
) -> tuple[Projection, tuple[CanonicalPassage, ...]]:
    if mode == "dense":
        current, rows = await _snapshot(db, owner_id, workspace_id)
        return current, rows

    async with runtime.lock(workspace_id):
        cached = runtime.lookup((workspace_id, projection.version))
        if cached is not None:
            return projection, cached[0]
        pending = runtime.building((workspace_id, projection.version))
        if pending is not None:
            return projection, pending
        current, rows = await _snapshot(db, owner_id, workspace_id)
        return current, rows


VECTOR_PAYLOAD = TypeAdapter(list[float])
RANK_PAYLOAD = TypeAdapter(list[UUID])


async def rank_passages(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    request: SearchRequest,
    clients: RetrievalClients,
    *,
    for_answer: bool = False,
    query_vector: list[float] | None = None,
    eligible: Callable[[Passage], bool] | None = None,
    before_embedding: Callable[[], Awaitable[None]] | None = None,
) -> RankedPassages:
    projection = await read_projection(db, owner_id, workspace_id)
    settings = clients.settings
    if not (settings.document_qa_enabled if for_answer else settings.retrieval_enabled):
        raise RetrievalUnavailable
    mode = request.mode or settings.retrieval_mode
    projection, rows = await _rows(
        db, owner_id, workspace_id, projection, clients.runtime, mode
    )
    allow_private = not for_answer or (
        settings.allow_hosted_private_pdfs and settings.allow_hosted_private_qa
    )
    candidates = {
        row.passage.evidence_id: row
        for row in rows
        if _matches(row.passage, request.filters, allow_private)
        and (eligible is None or eligible(row.passage))
    }
    if not candidates:
        return RankedPassages(projection, mode, [])
    if (
        projection.collection_id is None
        or projection.identity != clients.embedder.identity
    ):
        raise RetrievalUnavailable
    cache = clients.cache if query_vector is None else None
    vector_key = rank_key = None
    if cache is not None:
        vector_key = cache_key(
            "vector",
            owner_id,
            workspace_id,
            projection.version,
            projection.identity,
            projection.collection_id,
            clients.embedder.identity,
            clients.embedder.dimensions,
            clients.embedder.query_version,
            request.query,
        )
        filters = request.filters.model_dump(mode="json")
        for name in ("companies", "fiscal_years"):
            if filters[name]:
                filters[name] = sorted(filters[name])
        rank_key = cache_key(
            "rank",
            vector_key,
            filters,
            mode,
            request.top_k,
            CANDIDATES,
            RERANK_MODEL if mode == "reranked" else None,
            type(clients.reranker).__qualname__,
            settings.retrieval_reranker_cache_dir,
            sorted((str(chunk), row.content_hash) for chunk, row in candidates.items()),
        )
        if before_embedding is not None:
            await before_embedding()
        ranked_ids = await cache.get(rank_key, RANK_PAYLOAD)
        if (
            ranked_ids is not None
            and len(ranked_ids) <= request.top_k
            and len(ranked_ids) == len(set(ranked_ids))
            and set(ranked_ids) <= candidates.keys()
        ):
            await check_projection(db, owner_id, workspace_id, projection)
            return RankedPassages(
                projection, mode, [candidates[chunk] for chunk in ranked_ids]
            )
    # A failed adapter call may coincide with a reset or deletion.
    try:
        if mode != "dense":
            sparse = await clients.runtime.build(
                (workspace_id, projection.version), rows
            )
        await clients.index.inspect_projection(
            workspace_id,
            projection.collection_id,
            clients.embedder.identity,
            clients.embedder.dimensions,
        )
        if query_vector is None and before_embedding is not None:
            await before_embedding()
        vector = query_vector
        if vector_key is not None:
            vector = await cache.get(vector_key, VECTOR_PAYLOAD)
            if vector is not None:
                try:
                    check_vectors([vector], 1, clients.embedder.dimensions)
                    if not any(vector):
                        vector = None
                except IngestionError:
                    vector = None
        computed = vector is None
        if computed:
            with phase("embed_query"):
                vector = await clients.embedder.embed_query(request.query)
        check_vectors([vector], 1, clients.embedder.dimensions)
        if not any(vector):
            raise RetrievalUnavailable
        if computed and vector_key is not None:
            await cache.put(vector_key, VECTOR_PAYLOAD, vector, 86_400)
        with phase("rank_documents"):
            dense = await clients.index.query(
                projection.collection_id, vector, set(candidates), CANDIDATES
            )
        ranked = dense
        if mode != "dense":
            ranked = fuse(
                dense,
                await clients.runtime.run(
                    lambda: bm25(sparse, candidates, request.query)
                ),
            )
        if mode == "reranked":
            ordered = [candidates[chunk].passage for chunk in ranked]
            reranked = await clients.runtime.run(
                lambda: clients.reranker.rank(request.query, ordered)
            )
            if len(reranked) != len(ranked) or set(reranked) != set(ranked):
                raise RetrievalUnavailable
            ranked = reranked
    except (IngestionError, RetrievalUnavailable, OverflowError):
        await check_projection(db, owner_id, workspace_id, projection)
        raise RetrievalUnavailable from None
    ranked = ranked[: request.top_k]
    if rank_key is not None:
        await check_projection(db, owner_id, workspace_id, projection)
        await cache.put(rank_key, RANK_PAYLOAD, ranked, 1800)
    return RankedPassages(projection, mode, [candidates[chunk] for chunk in ranked])


async def search_documents(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    request: SearchRequest,
    clients: RetrievalClients,
    *,
    query_vector: list[float] | None = None,
) -> SearchResponse:
    result = await rank_passages(
        db, owner_id, workspace_id, request, clients, query_vector=query_vector
    )
    await check_projection(db, owner_id, workspace_id, result.projection)
    return SearchResponse(
        mode=result.mode,
        index_version=result.projection.version,
        passages=[row.passage for row in result.passages],
    )
