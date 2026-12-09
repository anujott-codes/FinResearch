import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from random import uniform
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.research_graph import ResearchRuntime, ResearchState
from app.db.models import Report, ResearchRun, Workspace
from app.schemas.research import (
    AcceptedRun,
    ActiveRun,
    FailedRun,
    ResearchRunResponse,
    RunError,
    RunHistory,
    RunStatus,
)
from app.schemas.retrieval import SearchRequest
from app.services.reports import (
    build_report,
    insert_report,
    read_saved,
    run_response,
    saved_report_visible,
)
from app.services.research import verify_result
from app.services.research_errors import ResearchNotFound
from app.services.research_evidence import ResearchScope, read_scope
from app.services.workspaces import lock_workspace, require_active_workspace

ATTEMPT_SECONDS = 90
HARD_LIMIT = 120
LEASE_SECONDS = 150
RUN_LIFETIME = timedelta(minutes=15)
PUBLISH_STALE = timedelta(seconds=90)
MAX_ATTEMPTS = 3


class KeyConflict(Exception):
    pass


class LostClaim(Exception):
    pass


@dataclass(frozen=True)
class Delivery:
    run_id: UUID
    generation: int


@dataclass(frozen=True)
class Claim:
    delivery: Delivery
    scope: ResearchScope
    request: SearchRequest
    request_id: UUID | None
    attempts: int
    created_at: datetime
    started_at: datetime


async def clock(db: AsyncSession):
    return await db.scalar(select(func.clock_timestamp()))


def pairs(scope: ResearchScope) -> list[list]:
    return [list(pair) for pair in sorted(scope.pairs)]


def request_payload(body: SearchRequest) -> dict:
    payload = body.model_dump(mode="json")
    for key in ("companies", "fiscal_years"):
        values = payload["filters"][key]
        if values is not None:
            payload["filters"][key] = sorted(values)
    return payload


async def admit(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    body: SearchRequest,
    key: str | None,
    request_id: UUID,
) -> tuple[AcceptedRun, Delivery | None]:
    result = await stage_admission(db, owner_id, workspace_id, body, key, request_id)
    await db.commit()
    return result


async def stage_admission(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    body: SearchRequest,
    key: str | None,
    request_id: UUID,
) -> tuple[AcceptedRun, Delivery | None]:
    """Stage a run so its caller can commit related records in the same transaction."""
    await lock_workspace(db, owner_id, workspace_id)
    payload = request_payload(body)
    digest = sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    key_digest = sha256(key.encode()).hexdigest() if key else None
    if key_digest is not None:
        existing = await db.scalar(
            select(ResearchRun).where(
                ResearchRun.workspace_id == workspace_id,
                ResearchRun.idempotency_digest == key_digest,
            )
        )
        if existing is not None:
            if existing.request_digest != digest:
                raise KeyConflict
            result = AcceptedRun(
                run_id=existing.id,
                workspace_id=workspace_id,
                created_at=existing.created_at,
            )
            return result, None
    scope = await read_scope(db, owner_id, workspace_id)
    now = await clock(db)
    run = ResearchRun(
        workspace_id=workspace_id,
        query=payload.pop("query"),
        authorized_pairs=[],
        admitted_pairs=pairs(scope),
        request_envelope={"version": 1, **payload},
        request_digest=digest,
        idempotency_digest=key_digest,
        admission_request_id=request_id,
        created_at=now,
        next_attempt_at=now,
        generation=1,
        status="queued",
    )
    db.add(run)
    await db.flush()
    result = AcceptedRun(run_id=run.id, workspace_id=workspace_id, created_at=now)
    delivery = Delivery(run.id, run.generation)
    return result, delivery


async def mark_published(db: AsyncSession, delivery: Delivery) -> None:
    await db.execute(
        update(ResearchRun)
        .where(
            ResearchRun.id == delivery.run_id,
            ResearchRun.generation == delivery.generation,
            ResearchRun.status == "queued",
        )
        .values(published_at=func.clock_timestamp())
    )
    await db.commit()


async def locked_run(db: AsyncSession, run_id: UUID) -> tuple[Workspace, ResearchRun]:
    workspace_id = (
        select(ResearchRun.workspace_id)
        .where(ResearchRun.id == run_id)
        .scalar_subquery()
    )
    workspace = await db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace_id, Workspace.deletion_started_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if workspace is None:
        raise LostClaim
    run = await db.scalar(
        select(ResearchRun)
        .where(ResearchRun.id == run_id, ResearchRun.workspace_id == workspace.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise LostClaim
    return workspace, run


def fail(run: ResearchRun, now, code: str) -> None:
    run.status = "failed"
    run.error_code = code
    run.finished_at = now
    run.next_attempt_at = run.lease_until = None


async def claim(db: AsyncSession, delivery: Delivery) -> Claim | None:
    async with db.begin():
        workspace, run = await locked_run(db, delivery.run_id)
        now = await clock(db)
        if (
            run.status != "queued"
            or run.generation != delivery.generation
            or run.next_attempt_at > now
        ):
            return None
        deadline = run.created_at + RUN_LIFETIME
        if now >= deadline:
            fail(run, now, "run_expired")
            return None
        scope = await read_scope(db, workspace.owner_id, workspace.id)
        if pairs(scope) != run.admitted_pairs:
            fail(run, now, "scope_changed")
            return None
        envelope = run.request_envelope or {}
        if envelope.get("version") != 1:
            fail(run, now, "invalid_query")
            return None
        try:
            body = SearchRequest.model_validate(
                {
                    "query": run.query,
                    **{k: v for k, v in envelope.items() if k != "version"},
                }
            )
        except ValidationError:
            fail(run, now, "invalid_query")
            return None
        run.status = "running"
        run.started_at = now
        run.attempts += 1
        run.lease_until = min(deadline, now + timedelta(seconds=LEASE_SECONDS))
        run.next_attempt_at = None
        return Claim(
            delivery,
            scope,
            body,
            run.admission_request_id,
            run.attempts,
            run.created_at,
            now,
        )


def retry_or_fail(run: ResearchRun, now, code: str, retryable: bool) -> None:
    if now >= run.created_at + RUN_LIFETIME:
        fail(run, now, "run_expired")
    elif not retryable:
        fail(run, now, code)
    elif run.attempts >= MAX_ATTEMPTS:
        fail(run, now, "attempts_exhausted")
    else:
        run.status = "queued"
        run.generation += 1
        delay = (5 if run.attempts == 1 else 15) + uniform(0, 2)
        run.next_attempt_at = min(
            run.created_at + RUN_LIFETIME, now + timedelta(seconds=delay)
        )
        run.published_at = run.lease_until = None


async def record_failure(
    db: AsyncSession, delivery: Delivery, code: str, retryable: bool
) -> None:
    async with db.begin():
        _, run = await locked_run(db, delivery.run_id)
        now = await clock(db)
        if (
            run.status != "running"
            or run.generation != delivery.generation
            or run.lease_until <= now
        ):
            raise LostClaim
        retry_or_fail(run, now, code, retryable)


async def complete(
    db: AsyncSession, claim_: Claim, context: ResearchRuntime, state: ResearchState
) -> ResearchRunResponse | None:
    content, citations = build_report(state)
    async with db.begin():
        workspace, run = await locked_run(db, claim_.delivery.run_id)
        if (
            run.status != "running"
            or run.generation != claim_.delivery.generation
            or run.lease_until <= await clock(db)
        ):
            raise LostClaim
        scope = await read_scope(db, workspace.owner_id, workspace.id)
        if pairs(scope) != run.admitted_pairs:
            fail(run, await clock(db), "scope_changed")
            return None
        await verify_result(db, context, state)
        now = await clock(db)
        if run.lease_until <= now:
            raise LostClaim
        lease_until = run.lease_until
        result = await insert_report(db, context, state, content, citations, run, now)
        if lease_until <= await clock(db):
            raise LostClaim
    return result


def needs_reconcile(now):
    return or_(
        and_(
            ResearchRun.status == "queued",
            ResearchRun.next_attempt_at <= now,
            or_(
                ResearchRun.published_at.is_(None),
                ResearchRun.published_at <= now - PUBLISH_STALE,
                ResearchRun.created_at <= now - RUN_LIFETIME,
            ),
        ),
        and_(ResearchRun.status == "running", ResearchRun.lease_until <= now),
    )


async def reconcile_run(db: AsyncSession, run_id: UUID) -> Delivery | None:
    async with db.begin():
        _, run = await locked_run(db, run_id)
        now = await clock(db)
        due = await db.scalar(
            select(ResearchRun.id).where(ResearchRun.id == run_id, needs_reconcile(now))
        )
        if due is None:
            return None
        if now >= run.created_at + RUN_LIFETIME:
            fail(run, now, "run_expired")
        elif run.status == "running":
            retry_or_fail(run, now, "dependency_unavailable", True)
        else:
            return Delivery(run.id, run.generation)
    return None


async def owned_status(
    db: AsyncSession, owner_id: UUID, run_id: UUID
) -> tuple[RunStatus, int]:
    run = await db.scalar(
        select(ResearchRun)
        .join(Workspace)
        .where(
            ResearchRun.id == run_id,
            Workspace.owner_id == owner_id,
            Workspace.deletion_started_at.is_(None),
        )
    )
    if run is None:
        raise ResearchNotFound
    if run.status == "completed":
        saved = await read_saved(db, owner_id, run_id, by_report=False)
        return ResearchRunResponse.model_validate(
            saved.model_dump(include=set(ResearchRunResponse.model_fields))
        ), run.generation
    return unfinished_status(run), run.generation


def unfinished_status(run: ResearchRun) -> ActiveRun | FailedRun:
    common = {
        "run_id": run.id,
        "workspace_id": run.workspace_id,
        "created_at": run.created_at,
    }
    if run.status == "failed":
        return FailedRun(
            **common, finished_at=run.finished_at, error=RunError(code=run.error_code)
        )
    return ActiveRun(**common, status=run.status, attempts=run.attempts)


async def history(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    *,
    reports: bool,
    limit: int,
    offset: int,
) -> RunHistory:
    await require_active_workspace(db, owner_id, workspace_id)
    visible_report = and_(
        ResearchRun.status == "completed",
        Report.id.is_not(None),
        saved_report_visible(),
    )
    rows = (
        await db.execute(
            select(ResearchRun, Report.id)
            .join(Workspace, Workspace.id == ResearchRun.workspace_id)
            .outerjoin(Report, Report.research_run_id == ResearchRun.id)
            .where(
                Workspace.id == workspace_id,
                Workspace.owner_id == owner_id,
                Workspace.deletion_started_at.is_(None),
                visible_report
                if reports
                else or_(ResearchRun.status != "completed", visible_report),
            )
            .order_by(ResearchRun.created_at.desc(), ResearchRun.id.desc())
            .limit(limit + 1)
            .offset(offset)
        )
    ).all()
    return RunHistory(
        items=[
            run_response(run, report_id)
            if report_id and run.status == "completed"
            else unfinished_status(run)
            for run, report_id in rows[:limit]
        ],
        has_more=len(rows) > limit,
    )
