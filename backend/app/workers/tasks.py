import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.ai.embeddings import GeminiEmbedder
from app.ai.indexing import ChromaIndex
from app.core.config import DatabaseSettings, IngestionSettings
from app.services.ingestion import IngestionClients, run_delivery
from app.services.ingestion_jobs import Dispatch
from app.services.sec import SECClient
from app.services.storage import open_storage
from app.workers.celery_app import app
from app.workers.publishing import TASK_NAME, dispatch_jobs

logger = logging.getLogger(__name__)


@asynccontextmanager
async def worker_sessions():
    engine = create_async_engine(
        DatabaseSettings().database_url.get_secret_value(),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"timeout": 5},
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@asynccontextmanager
async def worker_clients(settings: IngestionSettings):
    async with (
        Redis.from_url(
            settings.ingestion_cache_url.get_secret_value(),
            socket_connect_timeout=2,
            socket_timeout=2,
        ) as redis,
        httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as http,
    ):
        yield IngestionClients(
            sec=SECClient(http, redis, settings.sec_user_agent),
            storage=open_storage,
            embedder=GeminiEmbedder(http, settings.gemini_api_key.get_secret_value()),
            index=ChromaIndex(http, settings.chroma_url),
            allow_private_pdf=settings.allow_hosted_private_pdfs,
        )


async def execute(message: Dispatch) -> None:
    settings = IngestionSettings()
    if (
        not settings.ingestion_enabled
        or not settings.gemini_api_key.get_secret_value().strip()
    ):
        # The durable row stays queued for reconciliation after configuration is restored.
        logger.warning("Ingestion worker disabled or unconfigured")
        return
    async with (
        worker_sessions() as sessions,
        worker_clients(settings) as clients,
        sessions() as db,
    ):
        retry = await run_delivery(db, message, clients)
        if retry is not None:
            await dispatch_jobs(db, [retry])


@app.task(name=TASK_NAME)
def ingest(job_id: str, generation: int) -> None:
    try:
        asyncio.run(execute(Dispatch(UUID(job_id), generation)))
    except Exception:  # noqa: BLE001
        logger.error("Ingestion delivery interrupted", extra={"job_id": job_id})
        # Durable work can be replayed after restart without logging SDK payloads.
