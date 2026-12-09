import asyncio
import re
from time import monotonic
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.routing import APIRoute
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.ai.research_graph import ResearchRuntime
from app.ai.research_intent import comparative_plan, local_plan, prepare_report_request
from app.api.auth import Access, Settings
from app.api.dependencies import Database, Limit, Offset, Owner
from app.api.streaming import EventStream, event
from app.schemas.research import (
    AcceptedRun,
    ResearchAnswer,
    ResearchProgress,
    ResearchReport,
    RunError,
    RunHistory,
    RunStatus,
)
from app.schemas.retrieval import SearchRequest
from app.services.rate_limits import owner_limit
from app.services.reports import read_saved
from app.services.research import execute_research
from app.services.research_errors import (
    ResearchNotFound,
    ResearchRouteMismatch,
    ResearchUnavailable,
)
from app.services.research_evidence import read_scope
from app.services.research_runs import KeyConflict, admit, history, owned_status
from app.workers.research_publishing import dispatch, progress_channel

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
) -> ResearchAnswer:
    scope = await read_scope(db, owner_id, workspace_id)
    await db.rollback()
    context = research_runtime(request.app.state, scope, report=report)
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


def research_runtime(state, scope, *, report: bool = False) -> ResearchRuntime:
    configured = state.retrieval_resources
    return ResearchRuntime(
        scope=scope,
        sessions=state.session_factory,
        clients=configured.clients if configured else None,
        model=state.research_model,
        hosted_slots=state.research_slots,
        report=report,
        cache=getattr(state, "cache", None),
    )


router = APIRouter(prefix="/api/v1", tags=["research"], route_class=ResearchRoute)


@router.post(
    "/workspaces/{workspace_id}/research",
    status_code=202,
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
    settings: Settings,
) -> AcceptedRun:
    scope = await read_scope(db, owner_id, workspace_id)
    await db.rollback()
    if not request.app.state.operations.research_background_enabled:
        raise HTTPException(503, {"code": "background_disabled"})
    if "\x00" in body.query:
        raise ResearchRouteMismatch("invalid_query")
    scoped = prepare_report_request(body, scope.pairs)
    plan = local_plan(scoped) or comparative_plan(scoped)
    if plan is not None and plan.intent != "comparative":
        raise ResearchRouteMismatch(plan.clarification or "use_query")
    keys = request.headers.getlist("idempotency-key")
    if len(keys) > 1 or (keys and not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", keys[0])):
        raise HTTPException(422, {"code": "invalid_idempotency_key"})
    await owner_limit(
        request, owner_id, "report", production=settings.app_env == "production"
    )
    try:
        accepted, delivery = await admit(
            db,
            owner_id,
            workspace_id,
            body,
            keys[0] if keys else None,
            request.state.request_id,
        )
    except KeyConflict:
        raise HTTPException(409, {"code": "idempotency_conflict"}) from None
    if delivery is not None:
        await dispatch(db, delivery)
    response.headers["Location"] = f"/api/v1/research/{accepted.run_id}"
    response.headers["Cache-Control"] = "no-store"
    return accepted


@router.get("/research/{run_id}")
async def get_run(
    run_id: UUID, owner_id: Owner, db: Database, response: Response
) -> RunStatus:
    result, _ = await owned_status(db, owner_id, run_id)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/workspaces/{workspace_id}/research")
async def list_runs(
    workspace_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
    view: Literal["all", "reports"] = "all",
    limit: Limit = 20,
    offset: Offset = 0,
) -> RunHistory:
    result = await history(
        db,
        owner_id,
        workspace_id,
        reports=view == "reports",
        limit=limit,
        offset=offset,
    )
    response.headers["Cache-Control"] = "no-store"
    return result


async def progress_stream(state, owner_id: UUID, run_id: UUID):
    async def snapshot():
        async with state.session_factory() as db, asyncio.timeout(2):
            return await owned_status(db, owner_id, run_id)

    pubsub = state.control.pubsub(ignore_subscribe_messages=True)
    try:
        current, _ = await snapshot()
        if current.status in {"completed", "failed"}:
            yield event(current.status, current)
            return
        yield event("status", current)
        next_check, heartbeat = monotonic() + 3, monotonic() + 15
        try:
            await pubsub.subscribe(progress_channel(run_id))
            subscribed = True
        except RedisError:
            subscribed = False
        while True:
            message = None
            if subscribed:
                try:
                    message = await pubsub.get_message(timeout=0.25)
                except RedisError:
                    subscribed = False
            if not subscribed:
                await asyncio.sleep(0.25)
            if message or monotonic() >= next_check:
                latest, generation = await snapshot()
                if latest.status in {"completed", "failed"}:
                    yield event(latest.status, latest)
                    return
                if current != latest:
                    current = latest
                    yield event("status", current)
                next_check = monotonic() + 3
                if message and latest.status == "running":
                    try:
                        progress = ResearchProgress.model_validate_json(message["data"])
                    except ValidationError:
                        continue
                    if progress.generation == generation:
                        yield event("progress", progress)
            if monotonic() >= heartbeat:
                yield b": heartbeat\n\n"
                heartbeat = monotonic() + 15
    except ResearchNotFound:
        return
    except (SQLAlchemyError, OSError, TimeoutError):
        yield event("error", RunError(code="status_unavailable"))
    finally:
        await pubsub.aclose()


@router.get("/research/{run_id}/events", response_class=EventStream, status_code=200)
async def get_events(
    run_id: UUID, request: Request, owner_id: Owner, db: Database, claims: Access
):
    await owned_status(db, owner_id, run_id)
    await db.rollback()
    state = request.app.state
    return EventStream(state, claims[1], 300, progress_stream(state, owner_id, run_id))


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
