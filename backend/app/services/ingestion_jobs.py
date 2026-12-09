from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Company, Document, IngestionJob, Workspace, WorkspaceCompany
from app.schemas.ingestion import IngestRequest, JobSummary
from app.services.ingestion_errors import IngestionError

ATTEMPT_LIMIT = 3
LEASE_SECONDS = 660
PUBLISH_STALE_SECONDS = 120
ACTIVE = ("queued", "processing")


class IngestionTargetNotFound(Exception):
    pass


class LostAttempt(Exception):
    pass


@dataclass(frozen=True)
class Dispatch:
    job_id: UUID
    generation: int
    countdown: float = 0
    due_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Attempt:
    job_id: UUID
    workspace_id: UUID
    generation: int
    token: UUID


def selected_pair(workspace_id, company_id, fiscal_year):
    return exists().where(
        WorkspaceCompany.workspace_id == workspace_id,
        WorkspaceCompany.company_id == company_id,
        WorkspaceCompany.fiscal_year == fiscal_year,
    )


def relevant_jobs():
    return or_(
        IngestionJob.kind == "pdf",
        selected_pair(
            IngestionJob.workspace_id, IngestionJob.company_id, IngestionJob.fiscal_year
        ),
    )


def published_document():
    return and_(
        Document.deletion_started_at.is_(None),
        Document.published_config.is_not(None),
        or_(
            Document.document_type == "uploaded_pdf",
            and_(
                Document.document_type == "sec_10k",
                selected_pair(
                    Document.workspace_id, Document.company_id, Document.fiscal_year
                ),
            ),
        ),
    )


async def eligible_documents(db: AsyncSession, workspace_id: UUID) -> set[UUID]:
    return set(
        await db.scalars(
            select(Document.id).where(
                Document.workspace_id == workspace_id, published_document()
            )
        )
    )


async def refresh_workspace(db: AsyncSession, workspace: Workspace) -> None:
    await db.flush()
    jobs = (
        await db.execute(
            select(IngestionJob, Document.published_config)
            .outerjoin(Document, Document.id == IngestionJob.document_id)
            .where(IngestionJob.workspace_id == workspace.id, relevant_jobs())
        )
    ).all()
    states = [job.status for job, _ in jobs]
    sec_count = len(
        (
            await db.execute(
                select(WorkspaceCompany.company_id).where(
                    WorkspaceCompany.workspace_id == workspace.id
                )
            )
        ).all()
    )
    if any(status in ACTIVE for status in states):
        state = "processing"
    elif (
        jobs
        and sum(job.kind == "sec" for job, _ in jobs) == sec_count
        and all(status == "succeeded" for status in states)
    ):
        state = "ready"
    elif any(config or job.coverage.get("preferred_count", 0) for job, config in jobs):
        state = "partial"
    elif "failed" in states:
        state = "failed"
    else:
        state = "pending"
    if workspace.status != state:
        workspace.status = state
        workspace.updated_at = datetime.now(UTC)


async def set_document_state(db: AsyncSession, job: IngestionJob, state: str) -> None:
    if job.document_id is not None:
        doc = await db.get(Document, job.document_id)
        if doc is not None and doc.published_config is None:
            doc.ingestion_status = state
            doc.updated_at = datetime.now(UTC)


async def prepare(
    db: AsyncSession, workspace: Workspace, body: IngestRequest
) -> tuple[list[UUID], list[Dispatch]]:
    pairs = []
    if body.include_sec:
        pairs = (
            await db.execute(
                select(WorkspaceCompany.company_id, WorkspaceCompany.fiscal_year)
                .join(Company, WorkspaceCompany.company_id == Company.id)
                .where(WorkspaceCompany.workspace_id == workspace.id)
                .order_by(Company.ticker, WorkspaceCompany.fiscal_year)
            )
        ).all()
    if body.document_ids:
        valid = set(
            await db.scalars(
                select(Document.id).where(
                    Document.id.in_(body.document_ids),
                    Document.workspace_id == workspace.id,
                    Document.document_type == "uploaded_pdf",
                    Document.status == "uploaded",
                    Document.deletion_started_at.is_(None),
                )
            )
        )
        if valid != set(body.document_ids):
            raise IngestionTargetNotFound
    existing = {
        (job.company_id, job.fiscal_year, job.pdf_id): job
        for job in await db.scalars(
            select(IngestionJob).where(
                IngestionJob.workspace_id == workspace.id,
            )
        )
    }
    ids = []
    dispatches = []
    now = datetime.now(UTC)
    targets = [(company_id, year, None) for company_id, year in pairs]
    targets.extend((None, None, pdf_id) for pdf_id in body.document_ids)
    for company_id, year, pdf_id in targets:
        job = existing.get((company_id, year, pdf_id))
        if job is None:
            job = IngestionJob(
                id=uuid4(),
                workspace_id=workspace.id,
                kind="pdf" if pdf_id else "sec",
                company_id=company_id,
                fiscal_year=year,
                pdf_id=pdf_id,
                document_id=pdf_id,
                generation=1,
                status="queued",
                next_attempt_at=now,
            )
            db.add(job)
            await set_document_state(db, job, "queued")
        elif job.status == "failed":
            job.generation += 1
            job.attempts = 0
            job.status = "queued"
            job.published_at = job.started_at = job.finished_at = job.error_code = None
            job.next_attempt_at = job.updated_at = now
            await set_document_state(db, job, "queued")
        if (
            job.status == "queued"
            and job.published_at is None
            and job.next_attempt_at <= now
        ):
            dispatches.append(
                Dispatch(job.id, job.generation, due_at=job.next_attempt_at)
            )
        ids.append(job.id)
    await refresh_workspace(db, workspace)
    await db.commit()
    return ids, dispatches


async def summaries(
    db: AsyncSession, owner_id: UUID, ids: Sequence[UUID]
) -> list[JobSummary]:
    rows = (
        await db.execute(
            select(IngestionJob, Company.ticker)
            .join(Workspace, Workspace.id == IngestionJob.workspace_id)
            .outerjoin(Company, Company.id == IngestionJob.company_id)
            .where(
                IngestionJob.id.in_(ids),
                Workspace.owner_id == owner_id,
                Workspace.deletion_started_at.is_(None),
                relevant_jobs(),
            )
        )
    ).all()
    result = {job.id: summarize(job, ticker) for job, ticker in rows}
    return [result[job_id] for job_id in ids if job_id in result]


def summarize(job: IngestionJob, ticker: str | None) -> JobSummary:
    return JobSummary(
        id=job.id,
        workspace_id=job.workspace_id,
        kind=job.kind,
        ticker=ticker,
        fiscal_year=job.fiscal_year,
        pdf_id=job.pdf_id,
        document_id=job.document_id,
        status=job.status,
        attempts=job.attempts,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        next_attempt_at=job.next_attempt_at if job.status == "queued" else None,
        error_code=job.error_code
        or (
            "pending_publication"
            if job.status == "queued" and job.published_at is None
            else None
        ),
        missing_metrics=job.coverage.get("missing_metrics", []),
        conflict_warnings=job.coverage.get("conflict_warnings", []),
    )


async def mark_published(db: AsyncSession, dispatch: Dispatch) -> None:
    query = update(IngestionJob).where(
        IngestionJob.id == dispatch.job_id,
        IngestionJob.generation == dispatch.generation,
        IngestionJob.status == "queued",
    )
    if dispatch.due_at is not None:
        query = query.where(IngestionJob.next_attempt_at == dispatch.due_at)
    await db.execute(query.values(published_at=datetime.now(UTC)))
    await db.commit()


async def locked_job(
    db: AsyncSession,
    job_id: UUID,
) -> tuple[Workspace, IngestionJob]:
    workspace_id = await db.scalar(
        select(IngestionJob.workspace_id).where(IngestionJob.id == job_id)
    )
    workspace = await db.scalar(
        select(Workspace)
        .where(
            Workspace.id == workspace_id,
            Workspace.deletion_started_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if workspace is None:
        raise LostAttempt
    job = await db.scalar(
        select(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.workspace_id == workspace.id,
            relevant_jobs(),
        )
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise LostAttempt
    return workspace, job


async def claim(db: AsyncSession, message: Dispatch) -> Attempt:
    workspace, job = await locked_job(db, message.job_id)
    now = datetime.now(UTC)
    if (
        job.generation != message.generation
        or job.status != "queued"
        or job.next_attempt_at > now
        or job.attempts >= ATTEMPT_LIMIT
    ):
        raise LostAttempt
    job.status = "processing"
    job.attempts += 1
    job.attempt_token = uuid4()
    job.lease_until = now + timedelta(seconds=LEASE_SECONDS)
    job.started_at = job.updated_at = now
    job.error_code = None
    await set_document_state(db, job, "processing")
    await refresh_workspace(db, workspace)
    attempt = Attempt(job.id, workspace.id, job.generation, job.attempt_token)
    await db.commit()
    return attempt


async def guard(db: AsyncSession, attempt: Attempt) -> tuple[Workspace, IngestionJob]:
    workspace, job = await locked_job(db, attempt.job_id)
    if (
        workspace.id != attempt.workspace_id
        or job.generation != attempt.generation
        or job.status != "processing"
        or job.attempt_token != attempt.token
        or job.lease_until <= datetime.now(UTC)
    ):
        raise LostAttempt
    return workspace, job


async def finish(
    db: AsyncSession,
    workspace: Workspace,
    job: IngestionJob,
    error: IngestionError | None = None,
    delay: float = 0,
) -> Dispatch | None:
    now = datetime.now(UTC)
    job.attempt_token = job.lease_until = None
    job.updated_at = now
    job.error_code = error.code if error else None
    dispatch = None
    if error and error.retryable and job.attempts < ATTEMPT_LIMIT:
        job.status = "queued"
        job.published_at = None
        job.next_attempt_at = now + timedelta(seconds=delay)
        await set_document_state(db, job, "queued")
        dispatch = Dispatch(job.id, job.generation, delay, job.next_attempt_at)
    else:
        job.status = "failed" if error else "succeeded"
        job.finished_at = now
        if error:
            await set_document_state(db, job, "failed")
    await refresh_workspace(db, workspace)
    await db.commit()
    return dispatch


async def reconcile_job(db: AsyncSession, job_id: UUID) -> Dispatch | None:
    workspace, job = await locked_job(db, job_id)
    now = datetime.now(UTC)
    if job.status == "processing" and job.lease_until <= now:
        return await finish(
            db, workspace, job, IngestionError("attempt_expired", retryable=True)
        )
    cutoff = now - timedelta(seconds=PUBLISH_STALE_SECONDS)
    if (
        job.status == "queued"
        and job.next_attempt_at <= now
        and (job.published_at is None or job.published_at <= cutoff)
    ):
        return Dispatch(job.id, job.generation, due_at=job.next_attempt_at)
    return None
