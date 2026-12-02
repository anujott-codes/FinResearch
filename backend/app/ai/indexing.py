import asyncio
from uuid import UUID

import httpx

from app.core.config import ChromaSettings
from app.services.ingestion_errors import IngestionError

COLLECTIONS = "/api/v2/tenants/default_tenant/databases/default_database/collections"


def collection_name(workspace_id: UUID) -> str:
    return f"workspace-{workspace_id}"


class ChromaIndex:
    def __init__(self, http: httpx.AsyncClient, base_url: str) -> None:
        self.http = http
        self.base_url = base_url

    async def request(self, method: str, path: str, *, allow_missing=False, **kwargs):
        try:
            async with asyncio.timeout(12):
                response = await self.http.request(
                    method, f"{self.base_url}{COLLECTIONS}{path}", **kwargs
                )
            if allow_missing and response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json() if response.content else {}
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise IngestionError("index_unavailable", retryable=True) from exc

    async def ensure_collection(
        self,
        workspace_id: UUID,
        identity: str,
        dimensions: int,
        expected_id: UUID | None,
    ) -> UUID:
        metadata = {"embedding_identity": identity, "dimensions": dimensions}
        name = collection_name(workspace_id)
        if expected_id is None:
            record = await self.request(
                "POST",
                "",
                json={
                    "name": name,
                    "metadata": metadata,
                    "configuration": {"hnsw": {"space": "cosine"}},
                    "get_or_create": True,
                },
            )
        else:
            record = await self.request("GET", f"/{name}", allow_missing=True)
            if record is None or record.get("id") != str(expected_id):
                raise IngestionError("index_rebuild_required")
        try:
            if record["metadata"] != metadata or record.get("dimension") not in (
                None,
                dimensions,
            ):
                raise IngestionError("index_configuration_mismatch")
            return UUID(record["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise IngestionError("index_unavailable", retryable=True) from exc

    async def upsert(
        self,
        collection: UUID,
        ids: list[str],
        embeddings: list[list[float]],
        metadata: list[dict],
    ) -> None:
        await self.request(
            "POST",
            f"/{collection}/upsert",
            json={
                "ids": ids,
                "embeddings": embeddings,
                "metadatas": metadata,
            },
        )

    async def delete(self, workspace_id: UUID) -> None:
        await self.request(
            "DELETE", f"/{collection_name(workspace_id)}", allow_missing=True
        )


async def delete_workspace_index(workspace_id: UUID) -> None:
    try:
        settings = ChromaSettings()
    except ValueError as exc:
        raise IngestionError("index_unavailable", retryable=True) from exc
    async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
        await ChromaIndex(http, settings.chroma_url).delete(workspace_id)
