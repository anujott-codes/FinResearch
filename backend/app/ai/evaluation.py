"""Opt-in evaluation against a disposable workspace containing the frozen public corpus."""

import argparse
import asyncio
import json
import math
import platform
import statistics
from collections import defaultdict
from collections.abc import Iterable
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chunking import CHUNKER_VERSION, config_id
from app.ai.embeddings import GEMINI_IDENTITY
from app.ai.parsing import HTML_PARSER_VERSION
from app.ai.reranking import RERANK_MODEL
from app.core.config import RetrievalSettings
from app.db.models import Company, Document, DocumentChunk, Workspace
from app.db.session import standalone_sessions
from app.schemas.retrieval import Filters, Mode, SearchRequest
from app.services.document_qa import answer_question
from app.services.ingestion_errors import IngestionError
from app.services.ingestion_jobs import published_document
from app.services.retrieval import (
    RetrievalClients,
    retrieval_resources,
    search_documents,
)
from app.services.retrieval_errors import CorpusChanged, RetrievalUnavailable
from app.services.workspaces import WorkspaceNotFound

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Filing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: str
    year: int
    accession: str
    url: str
    original_sha256: Digest
    v1_original_sha256: Digest | None = None
    canonical_sha256: Digest
    chunks: Annotated[int, Field(gt=0)]


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: str
    year: int
    accession: str
    content_sha256: Digest
    section: str
    anchor: str


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    query: str
    filters: Filters
    review: bool
    labels: list[Label]


class Benchmark(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    parser: str
    chunker: str
    embedding_identity: str
    configuration: Digest
    filings: list[Filing]
    questions: list[Question]


class EvaluationError(Exception):
    pass


def canonical_fingerprint(
    chunks: Iterable[tuple[int, str, str | None, dict]],
) -> str:
    payload = json.dumps(
        list(chunks), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return sha256(payload.encode("utf-8")).hexdigest()


async def resolve_labels(
    db: AsyncSession, workspace_id: UUID, benchmark: Benchmark
) -> tuple[UUID, int, dict[str, set[UUID]], list[dict]]:
    rows = (
        await db.execute(
            select(
                Workspace.owner_id,
                Workspace.index_version,
                Workspace.vector_config,
                Workspace.vector_collection_id,
                Document.id.label("document_id"),
                Document.document_type,
                Document.fiscal_year,
                Document.accession_number,
                Document.source_url,
                Document.file_hash,
                Document.published_config,
                published_document().label("eligible"),
                Company.ticker,
                DocumentChunk.id.label("chunk_id"),
                DocumentChunk.position,
                DocumentChunk.content,
                DocumentChunk.content_hash,
                DocumentChunk.section,
                DocumentChunk.locator,
                DocumentChunk.parser_version,
                DocumentChunk.chunker_version,
            )
            .select_from(Workspace)
            .outerjoin(
                Document,
                and_(
                    Document.workspace_id == Workspace.id,
                    Document.published_config.is_not(None),
                ),
            )
            .outerjoin(Company, Document.company_id == Company.id)
            .outerjoin(
                DocumentChunk,
                and_(
                    DocumentChunk.document_id == Document.id,
                    DocumentChunk.configuration == Document.published_config,
                ),
            )
            .where(
                Workspace.id == workspace_id, Workspace.deletion_started_at.is_(None)
            )
            .order_by(Document.id, DocumentChunk.position)
        )
    ).all()
    await db.rollback()
    if (
        not rows
        or rows[0].vector_config != benchmark.embedding_identity
        or rows[0].vector_collection_id is None
    ):
        raise EvaluationError(
            "The evaluation workspace or its embedding projection is incompatible"
        )

    expected = {(f.ticker, f.year, f.accession, f.url): f for f in benchmark.filings}
    groups = defaultdict(list)
    lookup = defaultdict(set)
    for row in rows:
        if row.document_id is None:
            continue
        identity = (row.ticker, row.fiscal_year, row.accession_number, row.source_url)
        filing = f"{row.ticker} FY{row.fiscal_year} ({row.accession_number})"
        if row.document_type != "sec_10k":
            raise EvaluationError(
                "The workspace contains a published private or unsupported document"
            )
        if identity not in expected or not row.eligible:
            raise EvaluationError(f"Unexpected filing: {filing}")
        group = groups[identity]
        if group and row.document_id != group[0].document_id:
            raise EvaluationError(f"Duplicate published filing: {filing}")
        if (
            row.chunk_id is None
            or row.published_config != benchmark.configuration
            or row.parser_version != benchmark.parser
            or row.chunker_version != benchmark.chunker
        ):
            raise EvaluationError(
                f"Missing chunks or incompatible configuration: {filing}"
            )
        if row.position != len(group):
            raise EvaluationError(f"Noncontiguous chunk positions: {filing}")
        digest = sha256(row.content.encode("utf-8")).hexdigest()
        if digest != row.content_hash:
            raise EvaluationError(
                f"Incorrect stored text hash: {filing}, chunk {row.position}"
            )
        group.append(row)
        lookup[
            row.ticker,
            row.fiscal_year,
            row.accession_number,
            digest,
            row.section,
            row.locator.get("anchor"),
        ].add(row.chunk_id)

    filings = []
    for identity, expected_filing in expected.items():
        group = groups.get(identity, [])
        filing = f"{expected_filing.ticker} FY{expected_filing.year} ({expected_filing.accession})"
        if len(group) != expected_filing.chunks:
            raise EvaluationError(
                f"Expected {expected_filing.chunks} chunks for {filing}, found {len(group)}"
            )
        digest = canonical_fingerprint(
            (row.position, row.content_hash, row.section, row.locator) for row in group
        )
        if digest != expected_filing.canonical_sha256:
            raise EvaluationError(f"Canonical fingerprint differs: {filing}")
        filings.append(
            {
                **expected_filing.model_dump(),
                "observed_original_sha256": group[0].file_hash,
            }
        )

    relevant = {}
    for question in benchmark.questions:
        matches = set()
        for label in question.labels:
            ids = lookup.get(
                (
                    label.ticker,
                    label.year,
                    label.accession,
                    label.content_sha256,
                    label.section,
                    label.anchor,
                )
            )
            if not ids:
                raise EvaluationError(f"Unresolved label for {question.id}")
            matches.update(ids)
        relevant[question.id] = matches
    return rows[0].owner_id, rows[0].index_version, relevant, filings


def metrics(ranked: list[UUID], relevant: set[UUID]) -> tuple[float, float]:
    if not relevant:
        raise EvaluationError("Rank metrics require a positive label")
    top = ranked[:5]
    first = next((i for i, chunk in enumerate(top, 1) if chunk in relevant), None)
    return len(relevant.intersection(top)) / len(relevant), 1 / first if first else 0.0


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


async def evaluate(args: argparse.Namespace) -> dict:
    benchmark = Benchmark.model_validate_json(args.questions.read_text())
    if (
        benchmark.parser != HTML_PARSER_VERSION
        or benchmark.chunker != CHUNKER_VERSION
        or benchmark.embedding_identity != GEMINI_IDENTITY
        or benchmark.configuration != config_id(HTML_PARSER_VERSION, GEMINI_IDENTITY)
    ):
        raise EvaluationError(
            "The checked-in benchmark targets a different indexing configuration"
        )
    if (
        len({q.id for q in benchmark.questions}) != len(benchmark.questions)
        or len(benchmark.filings) != 6
        or {(f.ticker, f.year) for f in benchmark.filings}
        != {(ticker, year) for ticker in ("AAPL", "MSFT") for year in range(2022, 2025)}
    ):
        raise EvaluationError("Expected unique question IDs and six filing scopes")
    positives = [q for q in benchmark.questions if q.labels]
    if len(positives) < 18 or len(benchmark.questions) - len(positives) < 4:
        raise EvaluationError(
            "The benchmark requires at least 18 positives and four negatives"
        )
    # A local operator selects the disposable workspace. The production service still applies its normal owner filter.
    async with standalone_sessions() as sessions, sessions() as db:
        owner, index_version, relevant, filings = await resolve_labels(
            db, args.workspace_id, benchmark
        )
        corpus = {
            "benchmark": benchmark.version,
            "index_version": index_version,
            "filings": filings,
            "filing_count": len(filings),
            "chunk_count": sum(filing["chunks"] for filing in filings),
            "positive_questions": len(positives),
            "negative_questions": len(benchmark.questions) - len(positives),
        }
        if args.validate_only:
            return {"status": "validated", **corpus}

        settings = RetrievalSettings(allow_hosted_private_qa=False)
        if (
            not settings.retrieval_enabled
            or not settings.gemini_api_key.get_secret_value().strip()
        ):
            raise EvaluationError(
                "Enable hosted retrieval with an authorized key before live evaluation"
            )
        if args.qa and (
            not settings.document_qa_enabled or not settings.document_qa_model
        ):
            raise EvaluationError("Configure and enable hosted document Q&A for --qa")
        async with retrieval_resources(settings) as resources:
            query_format = resources.clients.embedder.query_version
            query_vectors = {}
            for q in positives:
                query_vectors[q.id] = await resources.clients.embedder.embed_query(
                    q.query
                )
                await asyncio.sleep(args.interval)

        async def search(
            q: Question,
            mode: Mode,
            clients: RetrievalClients,
            vector: list[float] | None = None,
        ):
            request = SearchRequest(query=q.query, filters=q.filters, mode=mode)
            async with asyncio.timeout(20):
                result = await search_documents(
                    db, owner, args.workspace_id, request, clients, query_vector=vector
                )
            if result.index_version != index_version:
                raise EvaluationError("The evaluation corpus changed during the run")
            return result.passages

        results = {}
        for mode in args.modes:
            async with retrieval_resources(settings) as resources:
                start = perf_counter()
                await search(positives[0], mode, resources.clients)
                cold_ms = (perf_counter() - start) * 1000
                await asyncio.sleep(args.interval)
                latency = []
                for _ in range(args.latency_repeats):
                    for q in benchmark.questions:
                        start = perf_counter()
                        await search(q, mode, resources.clients)
                        latency.append((perf_counter() - start) * 1000)
                        await asyncio.sleep(args.interval)

                scores = {}
                for q in positives:
                    passages = await search(
                        q, mode, resources.clients, query_vectors[q.id]
                    )
                    recall, mrr = metrics(
                        [p.evidence_id for p in passages], relevant[q.id]
                    )
                    scores[q.id] = {"recall_at_5": recall, "reciprocal_rank_at_5": mrr}
                results[mode] = {
                    "recall_at_5": statistics.mean(
                        s["recall_at_5"] for s in scores.values()
                    ),
                    "mrr_at_5": statistics.mean(
                        s["reciprocal_rank_at_5"] for s in scores.values()
                    ),
                    "cold_first_question_ms": cold_ms,
                    "p50_ms": statistics.median(latency),
                    "p95_ms": p95(latency),
                    "latency_samples": len(latency),
                    "per_question": scores,
                }

        reviews = {}
        if args.qa:
            async with retrieval_resources(settings) as resources:
                for q in benchmark.questions:
                    if not q.review and q.labels:
                        continue
                    request = SearchRequest(
                        query=q.query, filters=q.filters, mode=args.qa_mode
                    )
                    started = perf_counter()
                    try:
                        async with asyncio.timeout(35):
                            answer = await answer_question(
                                db,
                                owner,
                                args.workspace_id,
                                request,
                                resources.clients,
                                resources.generator,
                            )
                    except (RetrievalUnavailable, TimeoutError) as exc:
                        reviews[q.id] = {
                            "status": "error",
                            "error_type": type(exc).__name__,
                        }
                        await db.rollback()
                    else:
                        if answer.index_version != index_version:
                            raise EvaluationError(
                                "The evaluation corpus changed during Q&A"
                            )
                        reviews[q.id] = answer.model_dump(mode="json")
                    reviews[q.id]["elapsed_ms"] = (perf_counter() - started) * 1000
                    await asyncio.sleep(args.interval)
    return {
        **corpus,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "embedding_identity": benchmark.embedding_identity,
        "query_format": query_format,
        "reranker": {"model": RERANK_MODEL, "flashrank": version("flashrank")}
        if "reranked" in args.modes
        else None,
        "qa_model": settings.document_qa_model if args.qa else None,
        "qa_mode": args.qa_mode if args.qa else None,
        "latency_repeats": args.latency_repeats,
        "latency_method": "One first-use sample per mode and a warm nearest-rank P95 with uncached query embeddings. Includes DB and retrieval service, without HTTP route overhead.",
        "modes": results,
        "qa_review": reviews,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", type=UUID, required=True)
    parser.add_argument(
        "--questions", type=Path, default=Path("tests/fixtures/m4/questions.json")
    )
    parser.add_argument(
        "--modes",
        choices=["dense", "hybrid", "reranked"],
        nargs="+",
        default=["dense", "hybrid", "reranked"],
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate the public corpus and labels without using hosted providers",
    )
    parser.add_argument("--latency-repeats", type=int, default=1)
    parser.add_argument(
        "--interval",
        type=float,
        default=0.0,
        help="Seconds to wait between hosted queries",
    )
    parser.add_argument(
        "--qa",
        action="store_true",
        help="Also send selected public questions and passages to the configured generation model",
    )
    parser.add_argument(
        "--qa-mode", choices=["dense", "hybrid", "reranked"], default="hybrid"
    )
    args = parser.parse_args()
    if (
        args.latency_repeats < 1
        or not math.isfinite(args.interval)
        or args.interval < 0
    ):
        parser.error(
            "Use at least one latency repeat and a finite non-negative interval"
        )
    try:
        report = asyncio.run(evaluate(args))
    except EvaluationError as exc:
        parser.exit(1, f"Evaluation stopped. {exc}\n")
    except (
        CorpusChanged,
        WorkspaceNotFound,
        RetrievalUnavailable,
        IngestionError,
        TimeoutError,
        OSError,
        ValidationError,
    ) as exc:
        parser.exit(1, f"Evaluation failed with {type(exc).__name__}.\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
