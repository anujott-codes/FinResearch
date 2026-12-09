import asyncio
import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.research_intent import mentioned_scope, normalized, risk_heading
from app.ai.research_model import ResearchInputTooLarge, ResearchModel
from app.db.models import Company, Workspace, WorkspaceCompany
from app.schemas.research import (
    ChunkCitation,
    Excerpt,
    Gap,
    NarrativeClaim,
    Plan,
    Target,
)
from app.schemas.retrieval import Passage, SearchRequest
from app.services.research_errors import InvalidResearchOutput, ResearchUnavailable
from app.services.retrieval import Projection, RetrievalClients, rank_passages
from app.services.retrieval_errors import CorpusChanged, RetrievalUnavailable
from app.services.workspaces import WorkspaceNotFound

RISK_PREAMBLE = re.compile(
    r"including those described below|^when any one or more of these risks|"
    r"^because of the following factors|^the risks described below are not|"
    r"^this section should be read in conjunction",
    re.IGNORECASE,
)
OPERATING_SECTION = re.compile(
    r"^item\s+(?:1\b|7\b)(?:[.: –—-]|$)|\bmanagement.s discussion and analysis\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ResearchScope:
    owner_id: UUID
    workspace_id: UUID
    pairs: frozenset[tuple[str, int]]
    projection: Projection


async def read_scope(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID
) -> ResearchScope:
    rows = (
        await db.execute(
            select(
                Workspace.index_version,
                Workspace.vector_config,
                Workspace.vector_collection_id,
                Company.ticker,
                WorkspaceCompany.fiscal_year,
            )
            .select_from(Workspace)
            .outerjoin(WorkspaceCompany, WorkspaceCompany.workspace_id == Workspace.id)
            .outerjoin(Company, Company.id == WorkspaceCompany.company_id)
            .where(
                Workspace.id == workspace_id,
                Workspace.owner_id == owner_id,
                Workspace.deletion_started_at.is_(None),
            )
        )
    ).all()
    if not rows:
        raise WorkspaceNotFound
    return ResearchScope(
        owner_id,
        workspace_id,
        frozenset(
            (row.ticker, row.fiscal_year) for row in rows if row.ticker is not None
        ),
        Projection(*rows[0][:3]),
    )


async def check_scope(
    db: AsyncSession, expected: ResearchScope, *, documents: bool
) -> None:
    current = await read_scope(db, expected.owner_id, expected.workspace_id)
    if current.pairs != expected.pairs or (
        documents and current.projection != expected.projection
    ):
        raise CorpusChanged


@dataclass(frozen=True)
class Candidate:
    passage: Passage
    text: str


@dataclass
class DocumentResults:
    excerpts: list[Excerpt]
    citations: dict[UUID, ChunkCitation]
    gaps: list[Gap]


def normalized_text(text: str) -> str:
    return " ".join(text.split())


def passage_excerpts(passage: Passage, *, risk: bool = False) -> list[str]:
    chunks = re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z“])", passage.content)
    return [
        plain
        for value in chunks
        if 40 <= len(plain := normalized_text(value)) <= 700
        and len(plain.split()) >= 7
        and (passage.section or "").casefold() != plain.casefold()
        and (not risk or not RISK_PREAMBLE.search(plain))
        and not re.search(
            r"\btable of contents\b|\.{3,}\s*\d+\s*$", plain, re.IGNORECASE
        )
    ]


def risk_passage(passage: Passage) -> bool:
    return risk_heading(passage.section) and bool(passage_excerpts(passage, risk=True))


def operating_passage(passage: Passage) -> bool:
    return bool(OPERATING_SECTION.search(normalized_text(passage.section or "")))


async def retrieve_target(
    sessions: async_sessionmaker[AsyncSession],
    scope: ResearchScope,
    target: Target,
    request: SearchRequest,
    plan: Plan,
    clients: RetrievalClients | None,
    *,
    fallback: bool,
) -> list[Passage] | Gap:
    if (target.ticker, target.year) not in scope.pairs:
        return Gap(target_id=target.id, code="out_of_scope")
    if request.filters.document_type == "uploaded_pdf":
        return Gap(target_id=target.id, code="unsupported_document_type")
    if clients is None or not clients.settings.retrieval_enabled:
        return Gap(target_id=target.id, code="dependency_unavailable")
    comparative_risk = plan.intent == "comparative" and target.document_topic == "risk"
    comparative_business = (
        plan.intent == "comparative" and target.document_topic == "business"
    )
    mode = request.mode or clients.settings.retrieval_mode
    if comparative_risk:
        query = (
            "Specific threats to operations and financial results from technology, geopolitical events, compliance and disruption"
            if fallback
            else "Business risk factors involving competition, supply chain, cybersecurity, regulation and market demand"
        )
        if fallback and mode == "hybrid":
            mode = "dense"
    elif comparative_business:
        query = (
            f"Form 10-K Item 7 management discussion of financial results, business segments, "
            f"and drivers of performance: {plan.topic}"
            if fallback
            else f"Form 10-K business and operating performance: {plan.topic}"
        )
    elif fallback:
        query = f"Form 10-K discussion: {plan.topic or 'business risk factors'}"
    else:
        query = request.query
    filters = request.filters.model_copy(
        update={
            "companies": [target.ticker],
            "fiscal_years": [target.year],
            "document_type": "sec_10k",
            "section": None if comparative_risk else request.filters.section,
        }
    )
    search = SearchRequest(query=query, filters=filters, mode=mode, top_k=request.top_k)

    async def guard() -> None:
        async with sessions() as db:
            await check_scope(db, scope, documents=True)

    try:
        eligible = None
        if comparative_risk:
            eligible = risk_passage
        elif comparative_business and not fallback and request.filters.section is None:
            eligible = operating_passage
        async with sessions() as db, asyncio.timeout(10):
            result = await rank_passages(
                db,
                scope.owner_id,
                scope.workspace_id,
                search,
                clients,
                eligible=eligible,
                before_embedding=guard,
            )
    except (RetrievalUnavailable, TimeoutError):
        await guard()
        return Gap(target_id=target.id, code="dependency_unavailable")
    if result.projection != scope.projection:
        raise CorpusChanged
    return [row.passage for row in result.passages]


def admit_candidates(
    passages: dict[int, list[Passage]],
    budget: int,
) -> tuple[dict[int, dict[int, Candidate]], set[int]]:
    queues = {}
    truncated: set[int] = set()
    for target_id, rows in passages.items():
        seen = set()
        choices = []
        for row in rows:
            if row.document_type != "sec_10k":
                raise InvalidResearchOutput
            for excerpt in passage_excerpts(row, risk=risk_heading(row.section))[:3]:
                if excerpt not in seen:
                    choices.append(Candidate(row, excerpt))
                    seen.add(excerpt)
        queues[target_id] = iter(choices)
    pending = dict(queues)
    admitted: dict[int, dict[int, Candidate]] = {
        target_id: {} for target_id in passages
    }
    next_id = 1
    while pending:
        for target_id in list(pending):
            candidate = next(pending[target_id], None)
            if candidate is None:
                del pending[target_id]
                continue
            size = len(candidate.text.encode("utf-8"))
            if size > budget or next_id > 100:
                truncated.add(target_id)
                continue
            admitted[target_id][next_id] = candidate
            next_id += 1
            budget -= size
    return admitted, truncated


async def select_excerpts(
    sessions: async_sessionmaker[AsyncSession],
    scope: ResearchScope,
    request: SearchRequest,
    targets: list[Target],
    passages: dict[int, list[Passage]],
    model: ResearchModel | None,
    *,
    budget: int,
) -> DocumentResults:
    admitted, truncated = admit_candidates(passages, budget)
    active = {
        target_id: candidates
        for target_id, candidates in admitted.items()
        if candidates
    }
    output = DocumentResults([], {}, [])
    for target_id in admitted.keys() - active.keys():
        code = "budget_exhausted" if target_id in truncated else "no_passage"
        output.gaps.append(Gap(target_id=target_id, code=code))
    if not active:
        return output
    if model is None:
        output.gaps.extend(
            Gap(target_id=target_id, code="dependency_unavailable")
            for target_id in active
        )
        return output

    async def guard() -> None:
        async with sessions() as db:
            await check_scope(db, scope, documents=True)

    by_id = {target.id: target for target in targets}
    payload = {
        "question": request.query,
        "targets": [
            {
                "target_id": target_id,
                "ticker": by_id[target_id].ticker,
                "year": by_id[target_id].year,
                "topic": by_id[target_id].document_topic,
                "candidates": [
                    {"id": ident, "text": candidate.text}
                    for ident, candidate in candidates.items()
                ],
            }
            for target_id, candidates in active.items()
        ],
    }
    try:
        selected = await model.select(payload, guard)
    except InvalidResearchOutput:
        raise
    except (ResearchUnavailable, ResearchInputTooLarge) as error:
        code = (
            "budget_exhausted"
            if isinstance(error, ResearchInputTooLarge)
            else "dependency_unavailable"
        )
        output.gaps.extend(Gap(target_id=target_id, code=code) for target_id in active)
        return output
    choice_ids = [choice.target_id for choice in selected.choices]
    if len(choice_ids) != len(active) or set(choice_ids) != set(active):
        raise InvalidResearchOutput
    for choice in sorted(selected.choices, key=lambda item: item.target_id):
        target_id = choice.target_id
        candidates = active[target_id]
        ids = choice.excerpt_ids
        if len(set(ids)) != len(ids) or not set(ids) <= candidates.keys():
            raise InvalidResearchOutput
        if not ids:
            output.gaps.append(Gap(target_id=target_id, code="insufficient_evidence"))
        target = by_id[target_id]
        for ident in ids:
            candidate = candidates[ident]
            row = candidate.passage
            if (
                (row.ticker, row.fiscal_year) != (target.ticker, target.year)
                or not row.source.url
                or normalized_text(candidate.text) not in normalized_text(row.content)
            ):
                raise InvalidResearchOutput
            output.citations[row.evidence_id] = ChunkCitation(
                id=row.evidence_id,
                chunk_id=row.evidence_id,
                document_id=row.document_id,
                ticker=target.ticker,
                fiscal_year=target.year,
                section=row.section,
                url=row.source.url,
                anchor=row.source.anchor,
            )
            output.excerpts.append(
                Excerpt(
                    target_id=target_id,
                    text=candidate.text,
                    citation_id=row.evidence_id,
                )
            )
    return output


async def research_narrative(
    sessions: async_sessionmaker[AsyncSession],
    scope: ResearchScope,
    question: str,
    targets: list[Target],
    excerpts: list[Excerpt],
    model: ResearchModel,
    *,
    seconds: float,
) -> list[NarrativeClaim]:
    if not excerpts or seconds <= 0:
        return []
    by_target = {target.id: target for target in targets}
    evidence = {}
    budget = 3500
    for ident, excerpt in enumerate(excerpts, 1):
        size = len(excerpt.text.encode())
        if size > budget:
            continue
        target = by_target[excerpt.target_id]
        evidence[ident] = {
            "id": ident,
            "ticker": target.ticker,
            "year": target.year,
            "topic": target.document_topic,
            "text": excerpt.text,
        }
        budget -= size

    async def guard() -> None:
        async with sessions() as db:
            await check_scope(db, scope, documents=True)

    try:
        async with asyncio.timeout(seconds):
            draft = await model.draft(
                {"question": question, "excerpts": list(evidence.values())}, guard
            )
            candidates = {}
            for ident, claim in enumerate(draft.claims, 1):
                sources = set(claim.excerpt_ids)
                if (
                    len(sources) != len(claim.excerpt_ids)
                    or not sources <= evidence.keys()
                ):
                    continue
                supports = [evidence[source] for source in claim.excerpt_ids]
                tickers = {source["ticker"] for source in supports}
                mentioned, _ = mentioned_scope(normalized(claim.text))
                if (
                    re.search(r"\d|[%$€£]", claim.text)
                    or not mentioned <= tickers
                    or len({source["topic"] for source in supports}) != 1
                    or (
                        re.search(
                            r"\bboth\b|\bwhereas\b|\bunlike\b",
                            claim.text,
                            re.IGNORECASE,
                        )
                        and len(tickers) < 2
                    )
                ):
                    continue
                candidates[ident] = {
                    "id": ident,
                    "claim": claim.text,
                    "excerpts": supports,
                }
            if not candidates:
                return []
            review = await model.review({"claims": list(candidates.values())}, guard)
    except (ResearchUnavailable, ResearchInputTooLarge, TimeoutError):
        return []
    accepted = set(review.accepted_ids)
    if len(accepted) != len(review.accepted_ids) or not accepted <= candidates.keys():
        return []
    return [draft.claims[ident - 1] for ident in sorted(accepted)]
