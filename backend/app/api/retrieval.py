import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import Access, Settings
from app.api.dependencies import Database, Owner
from app.api.research import run_request
from app.api.streaming import EventStream, event
from app.schemas.research import QueryRequest, ResearchAnswer, RunError
from app.schemas.retrieval import AnswerResponse, Passage, SearchRequest, SearchResponse
from app.services.document_qa import answer_question
from app.services.rate_limits import owner_limit
from app.services.retrieval import (
    RetrievalResources,
    get_document_source,
    read_projection,
    search_documents,
)
from app.services.retrieval_errors import (
    CorpusChanged,
    CorpusTooLarge,
    RetrievalUnavailable,
)
from app.services.workspaces import WorkspaceNotFound

RETRIEVAL_BODY_LIMIT = 16 * 1024
BODY_TOO_LARGE = {413: {"description": "Request body exceeds 16 KiB"}}


async def resources(
    request: Request, workspace_id: UUID, owner_id: Owner, db: Database
) -> RetrievalResources:
    configured = request.app.state.retrieval_resources
    if configured is None:
        await read_projection(db, owner_id, workspace_id)
        raise RetrievalUnavailable
    return configured


Resources = Annotated[RetrievalResources, Depends(resources)]


class RetrievalRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        timeout = 35 if self.path.endswith("/query") else 20

        async def bounded(request: Request) -> Response:
            try:
                async with asyncio.timeout(timeout):
                    return await handler(request)
            except TimeoutError:
                raise RetrievalUnavailable from None

        return bounded


router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}",
    tags=["retrieval"],
    route_class=RetrievalRoute,
)


@router.post(
    "/documents/search", max_body_size=RETRIEVAL_BODY_LIMIT, responses=BODY_TOO_LARGE
)
async def search(
    workspace_id: UUID,
    body: SearchRequest,
    owner_id: Owner,
    db: Database,
    response: Response,
    configured: Resources,
    request: Request,
    settings: Settings,
) -> SearchResponse:
    await read_projection(db, owner_id, workspace_id)
    await owner_limit(
        request, owner_id, "document", production=settings.app_env == "production"
    )
    result = await search_documents(
        db, owner_id, workspace_id, body, configured.clients
    )
    response.headers["Cache-Control"] = "no-store"
    return result


class AnswerProgress(BaseModel):
    stage: str


def accepts_stream(request: Request) -> bool:
    for value in request.headers.getlist("accept"):
        for entry in value.split(","):
            media, *parameters = entry.lower().split(";")
            if media.strip() != "text/event-stream":
                continue
            quality = next(
                (
                    part.split("=", 1)[1].strip()
                    for part in parameters
                    if part.strip().startswith("q=")
                ),
                "1",
            )
            try:
                if 0 < float(quality) <= 1:
                    return True
            except ValueError:
                continue
    return False


async def answer_stream(state, owner_id, workspace_id, body, configured):
    stages = asyncio.Queue(maxsize=3)

    async def progress(stage):
        stages.put_nowait(stage)

    async def answer():
        async with asyncio.timeout(35), state.session_factory() as db:
            result = await answer_question(
                db,
                owner_id,
                workspace_id,
                body,
                configured.clients,
                configured.generator,
                progress,
            )
            current = await read_projection(db, owner_id, workspace_id)
            if result.index_version != current.version:
                raise CorpusChanged
            return result

    work = asyncio.create_task(answer())
    reader = asyncio.create_task(stages.get())
    try:
        while True:
            done, _ = await asyncio.wait(
                {work, reader}, timeout=15, return_when=asyncio.FIRST_COMPLETED
            )
            if reader in done:
                yield event("progress", AnswerProgress(stage=reader.result()))
                reader = asyncio.create_task(stages.get())
            if work in done:
                while not stages.empty():
                    yield event("progress", AnswerProgress(stage=stages.get_nowait()))
                yield event("result", work.result())
                return
            if not done:
                yield b": heartbeat\n\n"
    except WorkspaceNotFound:
        return
    except (CorpusChanged, CorpusTooLarge):
        yield event("error", RunError(code="corpus_changed"))
    except (RetrievalUnavailable, SQLAlchemyError, OSError, TimeoutError):
        yield event("error", RunError(code="retrieval_unavailable"))
    finally:
        for task in (work, reader):
            task.cancel()
        await asyncio.gather(work, reader, return_exceptions=True)


@router.post(
    "/query",
    max_body_size=RETRIEVAL_BODY_LIMIT,
    responses=BODY_TOO_LARGE,
    response_model=AnswerResponse | ResearchAnswer,
)
async def query(
    workspace_id: UUID,
    body: QueryRequest,
    request: Request,
    owner_id: Owner,
    db: Database,
    response: Response,
    settings: Settings,
    claims: Access,
) -> AnswerResponse | ResearchAnswer | Response:
    await read_projection(db, owner_id, workspace_id)
    stream = accepts_stream(request)
    response.headers["Vary"] = "Accept"
    production = settings.app_env == "production"
    if body.workflow == "research":
        if stream:
            raise HTTPException(
                406, {"code": "stream_not_supported"}, headers={"Vary": "Accept"}
            )
        await owner_limit(request, owner_id, "query", production=production)
        result = await run_request(
            request, body, db, owner_id, workspace_id, report=False
        )
    else:
        await owner_limit(request, owner_id, "document", production=production)
        configured = await resources(request, workspace_id, owner_id, db)
        if stream:
            if not configured.clients.settings.document_qa_enabled:
                raise RetrievalUnavailable
            return EventStream(
                request.app.state,
                claims[1],
                40,
                answer_stream(
                    request.app.state, owner_id, workspace_id, body, configured
                ),
                vary="Accept",
            )
        result = await answer_question(
            db, owner_id, workspace_id, body, configured.clients, configured.generator
        )
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/evidence/{evidence_id}")
async def evidence(
    workspace_id: UUID,
    evidence_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
) -> Passage:
    result = await get_document_source(db, owner_id, workspace_id, evidence_id)
    response.headers["Cache-Control"] = "no-store"
    return result
