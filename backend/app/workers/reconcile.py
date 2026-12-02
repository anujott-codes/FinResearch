import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select, update

from app.ai.indexing import delete_workspace_index
from app.db.models import Document, IngestionJob, Workspace
from app.services.ingestion_jobs import (
    ACTIVE,
    PUBLISH_STALE_SECONDS,
    LostAttempt,
    eligible_documents,
    reconcile_job,
    refresh_workspace,
    relevant_jobs,
)
from app.workers.publishing import dispatch_jobs
from app.workers.tasks import worker_sessions


async def reconcile(limit: int = 100) -> int:
    now = datetime.now(UTC)
    stale = now - timedelta(seconds=PUBLISH_STALE_SECONDS)
    async with worker_sessions() as sessions, sessions() as db:
        ids = list(
            await db.scalars(
                select(IngestionJob.id)
                .join(Workspace, Workspace.id == IngestionJob.workspace_id)
                .where(
                    Workspace.deletion_started_at.is_(None),
                    relevant_jobs(),
                    or_(
                        and_(
                            IngestionJob.status == "processing",
                            IngestionJob.lease_until <= now,
                        ),
                        and_(
                            IngestionJob.status == "queued",
                            IngestionJob.next_attempt_at <= now,
                            or_(
                                IngestionJob.published_at.is_(None),
                                IngestionJob.published_at <= stale,
                            ),
                        ),
                    ),
                )
                .order_by(IngestionJob.updated_at, IngestionJob.id)
                .limit(limit)
            )
        )
        await db.rollback()
        for job_id in ids:
            try:
                item = await reconcile_job(db, job_id)
            except LostAttempt:
                await db.rollback()
                continue
            await db.commit()
            if item is not None:
                await dispatch_jobs(db, [item])
        return len(ids)


async def reset_index(workspace_id: UUID) -> None:
    """Invalidate a projection before replacing it with regular ingestion jobs."""
    async with worker_sessions() as sessions, sessions() as db:
        workspace = await db.scalar(
            select(Workspace)
            .where(
                Workspace.id == workspace_id, Workspace.deletion_started_at.is_(None)
            )
            .with_for_update()
        )
        if workspace is None:
            raise ValueError("Workspace is absent or deleting")
        busy = await db.scalar(
            select(IngestionJob.id)
            .where(
                IngestionJob.workspace_id == workspace_id,
                IngestionJob.status.in_(ACTIVE),
            )
            .limit(1)
        )
        if busy is not None:
            raise ValueError("Wait for active ingestion jobs to finish")
        if workspace.vector_config is None:
            return
        if await eligible_documents(db, workspace_id):
            workspace.index_version += 1
        indexed = select(Document.id).where(
            Document.workspace_id == workspace_id,
            Document.published_config.is_not(None),
        )
        await db.execute(
            update(IngestionJob)
            .where(
                IngestionJob.workspace_id == workspace_id,
                IngestionJob.document_id.in_(indexed),
            )
            .values(
                status="failed",
                error_code="index_rebuild_required",
                finished_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        await db.execute(
            update(Document)
            .where(
                Document.workspace_id == workspace_id,
                Document.published_config.is_not(None),
            )
            .values(
                published_config=None,
                ingestion_status="failed",
                updated_at=datetime.now(UTC),
            )
        )
        await refresh_workspace(db, workspace)
        await db.commit()
        workspace = await db.scalar(
            select(Workspace)
            .where(
                Workspace.id == workspace_id, Workspace.deletion_started_at.is_(None)
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if workspace is not None:
            if (
                await db.scalar(
                    select(IngestionJob.id)
                    .where(
                        IngestionJob.workspace_id == workspace_id,
                        IngestionJob.status.in_(ACTIVE),
                    )
                    .limit(1)
                )
                is not None
            ):
                raise ValueError("Pause ingestion requests before resetting the index")
            await delete_workspace_index(workspace_id)
            workspace.vector_config = workspace.vector_collection_id = None
            await db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Recover FinResearch ingestion from PostgreSQL"
    )
    parser.add_argument("--reset-index", type=UUID, metavar="WORKSPACE_UUID")
    args = parser.parse_args()
    if args.reset_index is not None:
        asyncio.run(reset_index(args.reset_index))
        print("Projection reset. Submit ingestion for the desired targets.")
    else:
        print(f"Examined {asyncio.run(reconcile())} ingestion jobs.")


if __name__ == "__main__":
    main()
