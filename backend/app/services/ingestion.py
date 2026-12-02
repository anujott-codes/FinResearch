import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from io import BytesIO
from random import uniform
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.ai.chunking import CHUNKER_VERSION, Chunk, config_id, make_chunks
from app.ai.embeddings import BATCH_SIZE, Embedder, check_vectors
from app.ai.indexing import ChromaIndex
from app.ai.parsing import (
    HTML_PARSER_VERSION,
    PDF_PARSER_VERSION,
    html_blocks,
    pdf_blocks,
)
from app.db.models import Company, Document, DocumentChunk
from app.services.documents import PDF_SIZE_LIMIT
from app.services.financial_facts import normalize, persist_facts
from app.services.ingestion_errors import IngestionError
from app.services.ingestion_jobs import (
    Attempt,
    Dispatch,
    LostAttempt,
    claim,
    finish,
    guard,
)
from app.services.sec import FISCAL_END, HTML_LIMIT, Filing, original_filing
from app.services.storage import StorageFactory, StorageUnavailable, StoredObjectInvalid

logger = logging.getLogger(__name__)


class SECFetcher(Protocol):
    async def filings(self, cik: str, earliest: date) -> dict[str, Filing]: ...
    async def facts(self, cik: str) -> dict: ...
    async def original(self, filing: Filing) -> bytes: ...


@dataclass(frozen=True)
class IngestionClients:
    sec: SECFetcher
    storage: StorageFactory
    embedder: Embedder
    index: ChromaIndex
    allow_private_pdf: bool


async def checked_original(
    factory: StorageFactory, doc: Document, maximum: int
) -> bytes:
    async with factory() as storage:
        content = await storage.get(doc.storage_key, min(doc.size_bytes, maximum))
    if len(content) != doc.size_bytes or sha256(content).hexdigest() != doc.file_hash:
        raise IngestionError("original_hash_mismatch")
    return content


async def stored_pdf(
    db: AsyncSession, attempt: Attempt, clients: IngestionClients
) -> tuple[Document, bytes | None]:
    async with db.begin():
        _, job = await guard(db, attempt)
        doc = await db.get(Document, job.pdf_id)
        if (
            doc is None
            or doc.status != "uploaded"
            or doc.document_type != "uploaded_pdf"
        ):
            raise IngestionError("document_unavailable")
        if not clients.allow_private_pdf:
            raise IngestionError("private_pdf_embeddings_disabled")
        if doc.published_config is not None:
            return doc, None
        configuration = config_id(PDF_PARSER_VERSION, clients.embedder.identity)
        if await has_canonical(db, doc.id, configuration):
            return doc, None
        return doc, await checked_original(clients.storage, doc, PDF_SIZE_LIMIT)


async def has_canonical(db: AsyncSession, doc_id: UUID, config: str) -> bool:
    return (
        await db.scalar(
            select(DocumentChunk.id)
            .where(
                DocumentChunk.document_id == doc_id,
                DocumentChunk.configuration == config,
            )
            .limit(1)
        )
        is not None
    )


async def filing_inputs(
    db: AsyncSession,
    attempt: Attempt,
    clients: IngestionClients,
) -> tuple[Document, bytes | None, str]:
    async with db.begin():
        _, job = await guard(db, attempt)
        company = await db.get(Company, job.company_id)
        company_id, ticker, cik, year = (
            company.id,
            company.ticker,
            company.cik,
            job.fiscal_year,
        )
    filings = await clients.sec.filings(cik, FISCAL_END[ticker][1])
    filing = original_filing(filings, ticker, year)
    facts = await clients.sec.facts(cik)
    observations = await run_in_threadpool(
        normalize, company_id, ticker, year, facts, filings
    )
    title = f"{ticker} FY{year} Form 10-K"
    async with db.begin():
        _, job = await guard(db, attempt)
        coverage = await persist_facts(db, company_id, year, observations)
        job.coverage = {
            "preferred_count": len(coverage.preferred),
            "missing_metrics": coverage.missing,
            "conflict_warnings": coverage.conflicts,
        }
        doc = await db.scalar(
            select(Document).where(
                Document.workspace_id == attempt.workspace_id,
                Document.company_id == company_id,
                Document.accession_number == filing.accession,
                Document.document_type == "sec_10k",
            )
        )
        if doc is not None:
            job.document_id = doc.id
            if doc.published_config is None:
                doc.ingestion_status = "processing"
            configuration = config_id(HTML_PARSER_VERSION, clients.embedder.identity)
            if doc.status == "stored" and (
                doc.published_config or await has_canonical(db, doc.id, configuration)
            ):
                return doc, None, title
    if doc is not None and doc.status == "stored":
        async with db.begin():
            await guard(db, attempt)
            return doc, await checked_original(clients.storage, doc, HTML_LIMIT), title

    content = await clients.sec.original(filing)
    digest = sha256(content).hexdigest()
    async with db.begin():
        _, job = await guard(db, attempt)
        if doc is None:
            doc_id = uuid4()
            doc = Document(
                id=doc_id,
                workspace_id=attempt.workspace_id,
                company_id=company_id,
                fiscal_year=year,
                document_type="sec_10k",
                source_url=filing.url,
                accession_number=filing.accession,
                filing_form=filing.form,
                report_date=filing.report_date,
                filed_date=filing.filed_date,
                content_type="text/html",
                size_bytes=len(content),
                file_hash=digest,
                storage_key=f"workspaces/{attempt.workspace_id}/documents/{doc_id}.html",
                status="uploading",
                ingestion_status="processing",
            )
            db.add(doc)
            await db.flush()
            job.document_id = doc_id
        elif doc.file_hash != digest or doc.size_bytes != len(content):
            raise IngestionError("original_hash_mismatch")
    async with db.begin():
        await guard(db, attempt)
        async with clients.storage() as storage:
            await storage.put(
                doc.storage_key, BytesIO(content), len(content), "text/html"
            )
        doc.status = "stored"
        doc.updated_at = datetime.now(UTC)
    return doc, content, title


def parse_chunks(doc: Document, original: bytes, configuration: str) -> list[Chunk]:
    blocks = (
        pdf_blocks(original)
        if doc.document_type == "uploaded_pdf"
        else html_blocks(original)
    )
    return make_chunks(doc.id, doc.file_hash, configuration, blocks)


async def index_document(
    db: AsyncSession,
    attempt: Attempt,
    clients: IngestionClients,
    doc: Document,
    original: bytes | None,
    title: str | None,
) -> Dispatch | None:
    is_private = doc.document_type == "uploaded_pdf"
    parser = PDF_PARSER_VERSION if is_private else HTML_PARSER_VERSION
    configuration = config_id(parser, clients.embedder.identity)
    if doc.published_config and doc.published_config != configuration:
        raise IngestionError("index_configuration_mismatch")
    if doc.published_config is None:
        chunks = (
            await run_in_threadpool(parse_chunks, doc, original, configuration)
            if original
            else []
        )
        async with db.begin():
            workspace, _ = await guard(db, attempt)
            if workspace.vector_config not in (None, clients.embedder.identity):
                raise IngestionError("index_configuration_mismatch")
            for offset in range(0, len(chunks), 100):
                rows = [
                    {
                        "id": c.id,
                        "document_id": doc.id,
                        "position": c.position,
                        "content": c.content,
                        "content_hash": c.content_hash,
                        "configuration": configuration,
                        "parser_version": parser,
                        "chunker_version": CHUNKER_VERSION,
                        "section": c.section,
                        "locator": c.locator,
                    }
                    for c in chunks[offset : offset + 100]
                ]
                await db.execute(
                    insert(DocumentChunk)
                    .values(rows)
                    .on_conflict_do_nothing(constraint="uq_document_chunks_position")
                )
            canonical = list(
                await db.scalars(
                    select(DocumentChunk)
                    .where(
                        DocumentChunk.document_id == doc.id,
                        DocumentChunk.configuration == configuration,
                    )
                    .order_by(DocumentChunk.position)
                )
            )
            if not canonical:
                raise IngestionError("document_text_missing")
            workspace.vector_config = clients.embedder.identity
        async with db.begin():
            workspace, _ = await guard(db, attempt)
            collection = await clients.index.ensure_collection(
                workspace.id,
                clients.embedder.identity,
                clients.embedder.dimensions,
                workspace.vector_collection_id,
            )
            workspace.vector_collection_id = collection
        for offset in range(0, len(canonical), BATCH_SIZE):
            batch = canonical[offset : offset + BATCH_SIZE]
            async with db.begin():
                await guard(db, attempt)
                if is_private and not clients.allow_private_pdf:
                    raise IngestionError("private_pdf_embeddings_disabled")
            vectors = await clients.embedder.embed([c.content for c in batch], title)
            check_vectors(vectors, len(batch), clients.embedder.dimensions)
            metadata = [
                {
                    "workspace_id": str(attempt.workspace_id),
                    "document_id": str(doc.id),
                    "document_type": doc.document_type,
                    "configuration": configuration,
                    "section": c.section or "",
                    **c.locator,
                    **(
                        {
                            "company_id": str(doc.company_id),
                            "fiscal_year": doc.fiscal_year,
                        }
                        if doc.company_id
                        else {}
                    ),
                }
                for c in batch
            ]
            async with db.begin():
                await guard(db, attempt)
                await clients.index.upsert(
                    collection, [str(c.id) for c in batch], vectors, metadata
                )

    async with db.begin():
        workspace, job = await guard(db, attempt)
        if doc.published_config is None:
            doc.published_config = configuration
            doc.ingestion_status = "indexed"
            doc.updated_at = datetime.now(UTC)
            workspace.index_version += 1
            workspace.updated_at = datetime.now(UTC)
        error = (
            IngestionError("missing_facts")
            if job.coverage.get("missing_metrics")
            else None
        )
        # finish owns the final commit of document, job and workspace.
        return await finish(db, workspace, job, error)


async def run_delivery(
    db: AsyncSession, message: Dispatch, clients: IngestionClients
) -> Dispatch | None:
    try:
        attempt = await claim(db, message)
    except LostAttempt:
        await db.rollback()
        return None
    try:
        async with db.begin():
            _, job = await guard(db, attempt)
            kind = job.kind
        title = None
        if kind == "pdf":
            doc, original = await stored_pdf(db, attempt, clients)
        else:
            doc, original, title = await filing_inputs(db, attempt, clients)
        return await index_document(db, attempt, clients, doc, original, title)
    except LostAttempt:
        await db.rollback()
        return None
    except IngestionError as exc:
        error = exc
    except StorageUnavailable:
        error = IngestionError("storage_unavailable", retryable=True)
    except StoredObjectInvalid:
        error = IngestionError("stored_original_invalid")
    except SQLAlchemyError:
        error = IngestionError("database_unavailable", retryable=True)
    except Exception:  # noqa: BLE001
        # External library failures may carry request bodies or secrets.
        logger.error(
            "Unhandled ingestion failure", extra={"job_id": str(attempt.job_id)}
        )
        error = IngestionError("ingestion_internal_error")
    await db.rollback()
    try:
        workspace, job = await guard(db, attempt)
        delay = max(error.retry_after, 5 * 2 ** (job.attempts - 1) + uniform(0, 2))
        return await finish(db, workspace, job, error, delay)
    except LostAttempt:
        await db.rollback()
        return None
