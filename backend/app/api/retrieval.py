import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.routing import APIRoute

from app.api.dependencies import Database, Owner
from app.api.research import run_request
from app.schemas.research import QueryRequest, ResearchAnswer, ResearchRunResponse
from app.schemas.retrieval import AnswerResponse, Passage, SearchRequest, SearchResponse
from app.services.document_qa import answer_question
from app.services.retrieval import (
    RetrievalResources,
    get_document_source,
    read_projection,
    search_documents,
)
from app.services.retrieval_errors import RetrievalUnavailable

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
) -> SearchResponse:
    result = await search_documents(
        db, owner_id, workspace_id, body, configured.clients
    )
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/query", max_body_size=RETRIEVAL_BODY_LIMIT, responses=BODY_TOO_LARGE)
async def query(
    workspace_id: UUID,
    body: QueryRequest,
    request: Request,
    owner_id: Owner,
    db: Database,
    response: Response,
) -> AnswerResponse | ResearchAnswer:
    if body.workflow == "research":
        result = await run_request(
            request, body, db, owner_id, workspace_id, report=False
        )
        assert not isinstance(result, ResearchRunResponse)
    else:
        configured = await resources(request, workspace_id, owner_id, db)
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
