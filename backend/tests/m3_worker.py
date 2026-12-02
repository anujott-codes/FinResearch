"""Celery integration harness with fixture SEC and deterministic embeddings."""

import asyncio
import os
import signal
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx
from m3_support import TestEmbedder, fixture_response

from app.ai.indexing import ChromaIndex
from app.services import ingestion
from app.services.ingestion_errors import IngestionError
from app.services.sec import SECClient
from app.services.storage import StorageUnavailable
from app.workers import tasks
from app.workers.celery_app import app as celery_app


class FaultIndex(ChromaIndex):
    async def upsert(self, collection, ids, embeddings, metadata):
        await super().upsert(collection, ids, embeddings, metadata)
        control = Path(os.environ["M3_FAULT_FILE"])
        action = control.read_text() if control.exists() else ""
        if action == "worker-loss":
            control.write_text("")
            os.kill(os.getpid(), signal.SIGKILL)
        if action == "index-failure":
            control.write_text("")
            raise IngestionError("test_index_failure")
        if action == "hold-write":
            control.write_text("write-held")
            async with asyncio.timeout(15):
                while control.read_text() == "write-held":
                    await asyncio.sleep(0.025)
            control.write_text("")


class FaultStorage:
    def __init__(self, storage):
        self.storage = storage

    async def get(self, key, maximum):
        return await self.storage.get(key, maximum)

    async def delete(self, key):
        await self.storage.delete(key)

    async def put(self, key, stream, size, content_type):
        await self.storage.put(key, stream, size, content_type)
        control = Path(os.environ["M3_FAULT_FILE"])
        if control.exists() and control.read_text() == "put-failure":
            control.write_text("")
            raise StorageUnavailable


production_clients = tasks.worker_clients
current_html_parser = ingestion.HTML_PARSER_VERSION


@asynccontextmanager
async def fixture_clients(settings):
    control = Path(os.environ["M3_FAULT_FILE"])
    ingestion.HTML_PARSER_VERSION = (
        "lxml-html-2"
        if control.exists() and control.read_text() == "parser-v2"
        else current_html_parser
    )
    async with (
        production_clients(settings) as clients,
        httpx.AsyncClient(transport=httpx.MockTransport(fixture_response)) as sec_http,
    ):

        @asynccontextmanager
        async def fault_storage():
            async with clients.storage() as storage:
                yield FaultStorage(storage)

        yield replace(
            clients,
            sec=SECClient(sec_http, clients.sec.redis, settings.sec_user_agent),
            embedder=TestEmbedder(),
            storage=fault_storage,
            index=FaultIndex(clients.index.http, settings.chroma_url),
        )


__all__ = ["celery_app"]

celery_app.conf.include = [*celery_app.conf.include, "m3_worker"]
tasks.worker_clients = fixture_clients
ingestion.BATCH_SIZE = 1
