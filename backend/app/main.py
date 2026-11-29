import asyncpg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.db.session import lifespan

app = FastAPI(title="FinResearch API", lifespan=lifespan)
app.include_router(health_router)
app.include_router(auth_router)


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
