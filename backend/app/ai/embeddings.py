import asyncio
import math
from collections.abc import Sequence
from typing import Protocol

import httpx

from app.core.telemetry import phase, usage
from app.services.ingestion_errors import IngestionError
from app.services.sec import retry_after

GEMINI_MODEL = "gemini-embedding-2"
GEMINI_DIMENSIONS = 768
GEMINI_IDENTITY = f"gemini:{GEMINI_MODEL}:{GEMINI_DIMENSIONS}:document-v1"
BATCH_SIZE = 32
ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:batchEmbedContents"


class Embedder(Protocol):
    identity: str
    dimensions: int

    async def embed(
        self, contents: Sequence[str], title: str | None
    ) -> list[list[float]]: ...


class QueryEmbedder(Protocol):
    identity: str
    dimensions: int
    query_version: str

    async def embed_query(self, query: str) -> list[float]: ...


class GeminiEmbedder:
    identity = GEMINI_IDENTITY
    dimensions = GEMINI_DIMENSIONS
    query_version = "search-result-v1"

    def __init__(self, http: httpx.AsyncClient, api_key: str) -> None:
        self.http = http
        self.api_key = api_key

    async def embed(
        self, contents: Sequence[str], title: str | None
    ) -> list[list[float]]:
        return await self._embed_texts(
            [f"title: {title or 'none'} | text: {content}" for content in contents]
        )

    async def embed_query(self, query: str) -> list[float]:
        if not self.api_key.strip():
            raise IngestionError("embedding_unavailable")
        vectors = await self._embed_texts([f"task: search result | query: {query}"])
        check_vectors(vectors, 1, self.dimensions)
        if not any(vectors[0]):
            raise IngestionError("embedding_invalid_response")
        return vectors[0]

    async def _embed_texts(self, inputs: Sequence[str]) -> list[list[float]]:
        requests = [
            {
                "model": f"models/{GEMINI_MODEL}",
                "content": {"parts": [{"text": content}]},
                "outputDimensionality": self.dimensions,
            }
            for content in inputs
        ]
        try:
            with phase("embedding") as observation:
                async with asyncio.timeout(20):
                    response = await self.http.post(
                        ENDPOINT,
                        headers={"x-goog-api-key": self.api_key},
                        json={"requests": requests},
                    )
                if response.status_code == 429 or response.status_code >= 500:
                    raise IngestionError(
                        "embedding_unavailable",
                        retryable=True,
                        retry_after=retry_after(response.headers.get("retry-after")),
                    )
                if response.status_code != 200:
                    raise IngestionError("embedding_rejected")
                body = response.json()
                vectors = [item["values"] for item in body["embeddings"]]
                usage("embedding", GEMINI_MODEL, body, observation)
                return vectors
        except (httpx.TransportError, TimeoutError) as exc:
            raise IngestionError("embedding_unavailable", retryable=True) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise IngestionError("embedding_invalid_response") from exc


def check_vectors(vectors: list[list[float]], count: int, dimensions: int) -> None:
    if len(vectors) != count or any(
        not isinstance(vector, list)
        or len(vector) != dimensions
        or any(
            type(value) not in (float, int) or not math.isfinite(value)
            for value in vector
        )
        for vector in vectors
    ):
        raise IngestionError("embedding_invalid_response")
