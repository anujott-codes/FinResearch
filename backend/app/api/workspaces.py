from uuid import UUID

from fastapi import APIRouter, Response
from sqlalchemy import select

from app.api.dependencies import Database, Limit, Offset, Owner, Storage
from app.db.models import Company
from app.schemas.workspaces import (
    FISCAL_YEARS,
    CompanyCatalog,
    CompanyResponse,
    PendingDeletion,
    PendingDeletionList,
    WorkspaceCreate,
    WorkspaceList,
    WorkspacePatch,
    WorkspaceResponse,
)
from app.services import workspaces

router = APIRouter(prefix="/api/v1", tags=["workspaces"])


@router.get("/companies")
async def catalog(owner_id: Owner, db: Database) -> CompanyCatalog:
    companies = await db.scalars(select(Company).order_by(Company.ticker))
    return CompanyCatalog(
        companies=[CompanyResponse.model_validate(company) for company in companies],
        fiscal_years=list(FISCAL_YEARS),
    )


@router.post("/workspaces", status_code=201)
async def create(
    body: WorkspaceCreate, owner_id: Owner, db: Database, response: Response
) -> WorkspaceResponse:
    response.headers["Cache-Control"] = "no-store"
    return await workspaces.create_workspace(db, owner_id, body)


@router.get("/workspaces")
async def list_owned(
    owner_id: Owner,
    db: Database,
    response: Response,
    limit: Limit = 50,
    offset: Offset = 0,
) -> WorkspaceList:
    response.headers["Cache-Control"] = "no-store"
    return WorkspaceList(
        items=await workspaces.list_workspaces(db, owner_id, limit, offset)
    )


@router.get("/workspaces/deletions")
async def deletions(
    owner_id: Owner,
    db: Database,
    response: Response,
    limit: Limit = 50,
    offset: Offset = 0,
) -> PendingDeletionList:
    response.headers["Cache-Control"] = "no-store"
    return PendingDeletionList(
        items=await workspaces.list_deletions(db, owner_id, limit, offset)
    )


@router.get("/workspaces/{workspace_id}/deletion")
async def deletion(
    workspace_id: UUID, owner_id: Owner, db: Database, response: Response
) -> PendingDeletion:
    result = await workspaces.get_deletion(db, owner_id, workspace_id)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/workspaces/{workspace_id}")
async def read(
    workspace_id: UUID, owner_id: Owner, db: Database, response: Response
) -> WorkspaceResponse:
    response.headers["Cache-Control"] = "no-store"
    return await workspaces.get_workspace(db, owner_id, workspace_id)


@router.patch("/workspaces/{workspace_id}")
async def patch(
    workspace_id: UUID,
    body: WorkspacePatch,
    owner_id: Owner,
    db: Database,
    response: Response,
) -> WorkspaceResponse:
    response.headers["Cache-Control"] = "no-store"
    return await workspaces.patch_workspace(db, owner_id, workspace_id, body)


@router.delete("/workspaces/{workspace_id}", status_code=204)
async def remove(
    workspace_id: UUID, owner_id: Owner, db: Database, storage: Storage
) -> Response:
    await workspaces.delete_workspace(db, owner_id, workspace_id, storage)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
