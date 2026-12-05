import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.routing import APIRoute

from app.ai.research_graph import ResearchRuntime
from app.api.dependencies import Database, Owner
from app.schemas.research import ResearchAnswer, ResearchReport, ResearchRunResponse
from app.schemas.retrieval import SearchRequest
from app.services.reports import read_saved
from app.services.research import execute_research
from app.services.research_errors import ResearchUnavailable
from app.services.research_evidence import read_scope

RESEARCH_BODY_LIMIT = 16 * 1024
BODY_TOO_LARGE = {413: {"description": "Request body exceeds 16 KiB"}}


class ResearchRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request) -> Response:
            try:
                async with asyncio.timeout(60):
                    return await handler(request)
            except TimeoutError:
                raise ResearchUnavailable from None

        return bounded


async def wait_for_disconnect(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def run_request(
    request: Request,
    body: SearchRequest,
    db: Database,
    owner_id: Owner,
    workspace_id: UUID,
    *,
    report: bool,
) -> ResearchAnswer | ResearchRunResponse:
    scope = await read_scope(db, owner_id, workspace_id)
    await db.rollback()
    configured = request.app.state.retrieval_resources
    context = ResearchRuntime(
        scope=scope,
        sessions=request.app.state.session_factory,
        clients=configured.clients if configured else None,
        model=request.app.state.research_model,
        hosted_slots=request.app.state.research_slots,
        report=report,
    )
    work = asyncio.create_task(execute_research(body, context))
    disconnect = asyncio.create_task(wait_for_disconnect(request))
    try:
        await asyncio.wait({work, disconnect}, return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            return work.result()
        raise HTTPException(499, "Client disconnected")
    finally:
        for task in (work, disconnect):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, disconnect, return_exceptions=True)


router = APIRouter(prefix="/api/v1", tags=["research"], route_class=ResearchRoute)


@router.post(
    "/workspaces/{workspace_id}/research",
    status_code=201,
    max_body_size=RESEARCH_BODY_LIMIT,
    responses=BODY_TOO_LARGE,
)
async def create_report(
    workspace_id: UUID,
    body: SearchRequest,
    request: Request,
    response: Response,
    owner_id: Owner,
    db: Database,
) -> ResearchRunResponse:
    result = await run_request(request, body, db, owner_id, workspace_id, report=True)
    assert isinstance(result, ResearchRunResponse)
    response.headers["Location"] = f"/api/v1/reports/{result.report_id}"
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/research/{run_id}")
async def get_run(
    run_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
) -> ResearchRunResponse:
    result = await read_saved(db, owner_id, run_id, by_report=False)
    response.headers["Cache-Control"] = "no-store"
    return ResearchRunResponse.model_validate(
        result.model_dump(include=set(ResearchRunResponse.model_fields))
    )


@router.get("/reports/{report_id}")
async def get_report(
    report_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
) -> ResearchReport:
    result = await read_saved(db, owner_id, report_id, by_report=True)
    response.headers["Cache-Control"] = "no-store"
    return result
