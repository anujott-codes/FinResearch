import asyncpg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.api.auth import router as auth_router
from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.api.ingestion import router as ingestion_router
from app.api.workspaces import router as workspaces_router
from app.db.session import lifespan
from app.services.documents import InvalidUpload
from app.services.ingestion_errors import IngestionError
from app.services.storage import StorageUnavailable
from app.services.workspaces import WorkspaceIngestionActive, WorkspaceNotFound

app = FastAPI(title="FinResearch API", lifespan=lifespan)
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(workspaces_router)
app.include_router(documents_router)
app.include_router(ingestion_router)


@app.exception_handler(RequestValidationError)
async def validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = [
        {"loc": list(error["loc"]), "type": error["type"], "msg": "Invalid input"}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeout)
@app.exception_handler(asyncpg.PostgresConnectionError)
@app.exception_handler(OSError)
async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Database unavailable"})


@app.exception_handler(WorkspaceNotFound)
async def workspace_not_found(request: Request, exc: WorkspaceNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Workspace not found"})


@app.exception_handler(StorageUnavailable)
async def storage_unavailable(
    request: Request, exc: StorageUnavailable
) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Storage unavailable"})


@app.exception_handler(InvalidUpload)
async def invalid_upload(request: Request, exc: InvalidUpload) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.reason})


@app.exception_handler(WorkspaceIngestionActive)
async def ingestion_active(
    request: Request, exc: WorkspaceIngestionActive
) -> JSONResponse:
    return JSONResponse(
        status_code=409, content={"detail": "Workspace ingestion is active"}
    )


@app.exception_handler(IngestionError)
async def ingestion_unavailable(request: Request, exc: IngestionError) -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"detail": "Ingestion resources unavailable"}
    )
