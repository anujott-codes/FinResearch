from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.dependencies import Database, Owner
from app.core.config import IngestionSettings, StorageSettings
from app.schemas.ingestion import IngestRequest, IngestResponse, JobSummary
from app.services.ingestion_jobs import IngestionTargetNotFound, prepare, summaries
from app.services.workspaces import lock_workspace
from app.workers.publishing import dispatch_jobs

router = APIRouter(prefix="/api/v1", tags=["ingestion"])


def ingestion_settings() -> IngestionSettings | None:
    try:
        settings = IngestionSettings()
        if settings.ingestion_enabled:
            StorageSettings()
            return settings
    except ValueError:
        pass
    return None


@router.post("/workspaces/{workspace_id}/ingest", status_code=202)
async def start(
    workspace_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
    settings: Annotated[IngestionSettings | None, Depends(ingestion_settings)],
    body: IngestRequest | None = None,
) -> IngestResponse:
    workspace = await lock_workspace(db, owner_id, workspace_id)
    body = body or IngestRequest()
    if (
        settings is not None
        and body.document_ids
        and not settings.allow_hosted_private_pdfs
    ):
        raise HTTPException(503, {"code": "private_pdf_embeddings_disabled"})
    if (
        settings is None
        or not settings.gemini_api_key.get_secret_value().strip()
        or (body.include_sec and not settings.sec_user_agent)
    ):
        raise HTTPException(503, "Ingestion unavailable for requested targets")
    try:
        ids, dispatches = await prepare(db, workspace, body)
    except IngestionTargetNotFound:
        raise HTTPException(404, "Ingestion target not found") from None
    await dispatch_jobs(db, dispatches)
    jobs = await summaries(db, owner_id, ids)
    if len(jobs) != len(ids):
        raise HTTPException(404, "Ingestion target not found")
    response.headers["Cache-Control"] = "no-store"
    return IngestResponse(jobs=jobs)


@router.get("/jobs/{job_id}")
async def poll(
    job_id: UUID, owner_id: Owner, db: Database, response: Response
) -> JobSummary:
    jobs = await summaries(db, owner_id, [job_id])
    if not jobs:
        raise HTTPException(404, "Ingestion job not found")
    response.headers["Cache-Control"] = "no-store"
    return jobs[0]
