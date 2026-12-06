from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.ai.indexing import delete_workspace_index
from app.db.models import Company, Document, IngestionJob, Workspace, WorkspaceCompany
from app.schemas.workspaces import (
    PendingDeletion,
    WorkspaceCreate,
    WorkspacePatch,
    WorkspaceResponse,
)
from app.services.ingestion_jobs import ACTIVE, eligible_documents, refresh_workspace
from app.services.storage import StorageFactory

MAX_POSTGRES_OFFSET = 2**63 - 1


class WorkspaceNotFound(Exception):
    pass


class WorkspaceIngestionActive(Exception):
    pass


def active_workspaces(owner_id: UUID) -> Select:
    return select(Workspace).where(
        Workspace.owner_id == owner_id, Workspace.deletion_started_at.is_(None)
    )


async def lock_workspace(
    session: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    *,
    include_deleting: bool = False,
) -> Workspace:
    query = select(Workspace).where(
        Workspace.id == workspace_id, Workspace.owner_id == owner_id
    )
    if not include_deleting:
        query = query.where(Workspace.deletion_started_at.is_(None))
    workspace = await session.scalar(
        query.with_for_update().execution_options(populate_existing=True)
    )
    if workspace is None:
        raise WorkspaceNotFound
    return workspace


async def require_active_workspace(
    session: AsyncSession, owner_id: UUID, workspace_id: UUID
) -> None:
    query = active_workspaces(owner_id).where(Workspace.id == workspace_id)
    if await session.scalar(query.with_only_columns(Workspace.id)) is None:
        raise WorkspaceNotFound


def workspace_response(
    workspace: Workspace, tickers: list[str], years: list[int]
) -> WorkspaceResponse:
    return WorkspaceResponse(
        id=workspace.id,
        name=workspace.name,
        companies=sorted(tickers),
        fiscal_years=sorted(years),
        status=workspace.status,
        created_at=workspace.created_at,
        updated_at=workspace.updated_at,
    )


def with_scope(query: Select) -> Select:
    pairs = select(WorkspaceCompany).where(
        WorkspaceCompany.workspace_id == Workspace.id
    )
    tickers = pairs.with_only_columns(
        func.array_agg(Company.ticker.distinct()), maintain_column_froms=True
    ).join(Company, Company.id == WorkspaceCompany.company_id)
    years = pairs.with_only_columns(
        func.array_agg(WorkspaceCompany.fiscal_year.distinct())
    )
    return query.add_columns(tickers.scalar_subquery(), years.scalar_subquery())


async def list_workspaces(
    session: AsyncSession, owner_id: UUID, limit: int, offset: int
) -> list[WorkspaceResponse]:
    if offset > MAX_POSTGRES_OFFSET:
        return []
    query = with_scope(active_workspaces(owner_id)).order_by(
        Workspace.created_at.desc(), Workspace.id.desc()
    )
    rows = await session.execute(query.limit(limit).offset(offset))
    return [
        workspace_response(workspace, tickers, years)
        for workspace, tickers, years in rows
    ]


async def get_workspace(
    session: AsyncSession, owner_id: UUID, workspace_id: UUID
) -> WorkspaceResponse:
    query = with_scope(active_workspaces(owner_id).where(Workspace.id == workspace_id))
    row = (await session.execute(query)).one_or_none()
    if row is None:
        raise WorkspaceNotFound
    return workspace_response(*row)


def pending_deletions(owner_id: UUID) -> Select:
    return select(Workspace.id, Workspace.name, Workspace.deletion_started_at).where(
        Workspace.owner_id == owner_id, Workspace.deletion_started_at.is_not(None)
    )


async def list_deletions(
    session: AsyncSession, owner_id: UUID, limit: int, offset: int
) -> list[PendingDeletion]:
    if offset > MAX_POSTGRES_OFFSET:
        return []
    query = pending_deletions(owner_id).order_by(
        Workspace.deletion_started_at.desc(), Workspace.id.desc()
    )
    rows = (await session.execute(query.limit(limit).offset(offset))).mappings()
    return [PendingDeletion.model_validate(row) for row in rows]


async def get_deletion(
    session: AsyncSession, owner_id: UUID, workspace_id: UUID
) -> PendingDeletion:
    query = pending_deletions(owner_id).where(Workspace.id == workspace_id)
    row = (await session.execute(query)).mappings().one_or_none()
    if row is None:
        raise WorkspaceNotFound
    return PendingDeletion.model_validate(row)


async def replace_scope(
    session: AsyncSession, workspace_id: UUID, tickers: list[str], years: list[int]
) -> None:
    company_ids = (
        await session.scalars(select(Company.id).where(Company.ticker.in_(tickers)))
    ).all()
    await session.execute(
        delete(WorkspaceCompany).where(WorkspaceCompany.workspace_id == workspace_id)
    )
    session.add_all(
        WorkspaceCompany(
            workspace_id=workspace_id, company_id=company_id, fiscal_year=year
        )
        for company_id in company_ids
        for year in years
    )


async def create_workspace(
    session: AsyncSession, owner_id: UUID, data: WorkspaceCreate
) -> WorkspaceResponse:
    workspace = Workspace(owner_id=owner_id, name=data.name)
    session.add(workspace)
    await session.flush()
    await replace_scope(session, workspace.id, data.companies, data.fiscal_years)
    await session.commit()
    return workspace_response(workspace, data.companies, data.fiscal_years)


async def patch_workspace(
    session: AsyncSession, owner_id: UUID, workspace_id: UUID, data: WorkspacePatch
) -> WorkspaceResponse:
    workspace = await lock_workspace(session, owner_id, workspace_id)
    tickers, years = (
        await session.execute(
            with_scope(select(Workspace).where(Workspace.id == workspace_id))
        )
    ).one()[1:]
    if data.companies is not None or data.fiscal_years is not None:
        requested_tickers = data.companies if data.companies is not None else tickers
        requested_years = data.fiscal_years if data.fiscal_years is not None else years
        if set(requested_tickers) != set(tickers) or set(requested_years) != set(years):
            busy = await session.scalar(
                select(IngestionJob.id)
                .where(
                    IngestionJob.workspace_id == workspace_id,
                    IngestionJob.status.in_(ACTIVE),
                )
                .limit(1)
            )
            if busy is not None:
                raise WorkspaceIngestionActive
            before = await eligible_documents(session, workspace_id)
            await replace_scope(
                session, workspace_id, requested_tickers, requested_years
            )
            if before != await eligible_documents(session, workspace_id):
                workspace.index_version += 1
            await refresh_workspace(session, workspace)
            tickers, years = requested_tickers, requested_years
    if data.name is not None:
        workspace.name = data.name
    workspace.updated_at = datetime.now(UTC)
    await session.commit()
    return workspace_response(workspace, tickers, years)


async def delete_workspace(
    session: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    storage_factory: StorageFactory,
) -> None:
    workspace = await lock_workspace(
        session, owner_id, workspace_id, include_deleting=True
    )
    if workspace.deletion_started_at is None:
        workspace.deletion_started_at = datetime.now(UTC)
    await session.commit()

    workspace = await lock_workspace(
        session, owner_id, workspace_id, include_deleting=True
    )
    if workspace.vector_config is not None:
        await delete_workspace_index(workspace_id)
    keys = (
        await session.scalars(
            select(Document.storage_key)
            .where(Document.workspace_id == workspace_id)
            .order_by(Document.id)
        )
    ).all()
    if keys:
        async with storage_factory() as storage:
            for key in keys:
                await storage.delete(key)
    await session.delete(workspace)
    await session.commit()
