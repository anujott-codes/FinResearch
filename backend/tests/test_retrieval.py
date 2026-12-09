import asyncio
from collections import Counter
from threading import Event
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.ai.embeddings import GEMINI_DIMENSIONS, GeminiEmbedder
from app.ai.indexing import ChromaIndex
from app.ai.retrieval import RankingRuntime, bm25, fuse, terms
from app.schemas.retrieval import SearchRequest
from app.services.ingestion_errors import IngestionError


def test_filters_and_ranks():
    request = SearchRequest(
        query=" AAPL FY2024 ",
        filters={"companies": [" aapl "], "section": " Risk Factors "},
    )
    assert request.query == "AAPL FY2024"
    assert request.filters.companies == ["AAPL"]
    assert request.filters.section == "risk factors"
    for kwargs in (
        {"top_k": True},
        {"top_k": 6},
        {"mode": "sparse"},
        {"filters": {"companies": ["aapl", "AAPL"]}},
        {"filters": {"fiscal_years": ["2024"]}},
        {"filters": {"companies": []}},
        {"filters": {"workspace_id": "foreign"}},
    ):
        with pytest.raises(ValidationError):
            SearchRequest(query="question", **kwargs)
    first, second, outside = (UUID(int=i) for i in (1, 2, 3))
    corpus = {
        first: Counter(terms("risk risks AAPL fy2024")),
        second: Counter(terms("risk risk risk")),
        outside: Counter(terms("fy2024 " * 100)),
    }
    assert terms("AAPL FY2024") == ["aapl", "fy2024"]
    assert bm25(corpus, [first, second], "risk fy2024") == [first, second]
    assert bm25(corpus, [first, second], "???") == []
    assert bm25(corpus, [first, second], "unique") == []
    assert fuse([outside, second], [first, second]) == [second, first, outside]


def test_cancelled_cpu_request_retains_slot_until_worker_finishes():
    async def run():
        runtime = RankingRuntime()
        started = [Event(), Event()]
        release = Event()

        def cpu(signal):
            signal.set()
            return release.wait(2)

        jobs = [
            asyncio.create_task(runtime.run(lambda event=event: cpu(event)))
            for event in started
        ]
        try:
            while not all(e.is_set() for e in started):
                await asyncio.sleep(0)
            jobs[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await jobs[0]
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(runtime.run(lambda: None), 0.02)
        finally:
            release.set()
            await asyncio.gather(*jobs, return_exceptions=True)
        assert await runtime.run(lambda: 42) == 42

    asyncio.run(run())


def test_sparse_cache_coalesces_and_evicts(monkeypatch):
    async def run():
        runtime = RankingRuntime()
        first, second, third = uuid4(), uuid4(), uuid4()
        builds = []

        def tokenize(rows):
            builds.append(rows)
            return {}

        monkeypatch.setattr("app.ai.retrieval.tokenize", tokenize)
        await asyncio.gather(*(runtime.build((first, 1), ()) for _ in range(6)))
        assert len(builds) == 1
        await runtime.build((first, 2), ())
        assert runtime.lookup((first, 1)) is None
        await runtime.build((second, 1), ())
        assert runtime.lookup((first, 2)) is not None
        await runtime.build((third, 1), ())
        assert list(runtime.cache) == [(first, 2), (third, 1)]

    asyncio.run(run())


@pytest.mark.parametrize("bad", [None, "foreign", "duplicate", "nan", "zero"])
def test_chroma_query_wire_shape_and_validation(bad):
    allowed = {UUID(int=1), UUID(int=2)}
    first, second = sorted(str(chunk) for chunk in allowed)

    async def run():
        def respond(request):
            import json

            assert request.method == "POST" and request.url.path.endswith("/query")
            body = json.loads(request.content)
            assert body == {
                "query_embeddings": [[1, 0]],
                "ids": [first, second],
                "n_results": 2,
                "include": ["distances"],
            }
            ids = [second, first]
            distances = [0.5, 0.5]
            if bad == "foreign":
                ids[0] = str(uuid4())
            elif bad == "duplicate":
                ids[0] = first
            elif bad == "nan":
                distances[0] = float("nan")
            elif bad == "zero":
                ids, distances = [], []
            return httpx.Response(
                200, content=json.dumps({"ids": [ids], "distances": [distances]})
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            index = ChromaIndex(http, "http://localhost")
            if bad:
                with pytest.raises(IngestionError):
                    await index.query(uuid4(), [1, 0], allowed, 20)
            else:
                assert await index.query(uuid4(), [1, 0], allowed, 20) == sorted(
                    allowed
                )

    asyncio.run(run())


def test_gemini_query_embedding_only_sends_query():
    async def run():
        def respond(request):
            import json

            [body] = json.loads(request.content)["requests"]
            assert body["outputDimensionality"] == 768
            assert body["content"]["parts"] == [
                {"text": "task: search result | query: risk?"}
            ]
            return httpx.Response(
                200, json={"embeddings": [{"values": [1] * GEMINI_DIMENSIONS}]}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            assert (
                await GeminiEmbedder(http, "fixture").embed_query("risk?") == [1] * 768
            )

    asyncio.run(run())


def test_benchmark_manifest_and_rank_metrics():
    from pathlib import Path

    from app.ai.evaluation import Benchmark, metrics, p95

    benchmark = Benchmark.model_validate_json(
        (Path(__file__).parent / "fixtures/m4/questions.json").read_text()
    )
    assert len(benchmark.filings) == 6
    assert sum(filing.chunks for filing in benchmark.filings) == 2382
    assert len([question for question in benchmark.questions if question.labels]) == 18
    assert (
        len([question for question in benchmark.questions if not question.labels]) == 4
    )
    first, second, third = (UUID(int=i) for i in (1, 2, 3))
    assert metrics([first, third], {second, third}) == (0.5, 0.5)
    assert metrics([first], {second}) == (0.0, 0.0)
    assert p95(list(range(1, 21))) == 19


@pytest.mark.parametrize("route", ["documents/search", "query"])
def test_retrieval_body_limit_applies_before_dependencies(route, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException, Request

    from app.api.dependencies import get_existing_user_id, get_session
    from app.api.retrieval import RETRIEVAL_BODY_LIMIT, resources
    from app.main import app

    calls = []

    async def owner(request: Request):
        calls.append("auth")
        if "authorization" not in request.headers:
            raise HTTPException(401)
        return uuid4()

    def session():
        calls.append("database")

    async def search(*args):
        return {"mode": "hybrid", "index_version": 0, "passages": []}

    async def ask(*args):
        return {
            "mode": "hybrid",
            "index_version": 0,
            "status": "insufficient_evidence",
            "statements": [],
            "citations": [],
        }

    def configured():
        calls.append("providers")
        return SimpleNamespace(clients=None, generator=None)

    for dependency, replacement in (
        (get_existing_user_id, owner),
        (get_session, session),
        (resources, configured),
    ):
        monkeypatch.setitem(app.dependency_overrides, dependency, replacement)
    from app.api.auth import get_access_claims

    async def scope(*args, **kwargs):
        return None

    monkeypatch.setitem(
        app.dependency_overrides, get_access_claims, lambda: (uuid4(), 0)
    )
    monkeypatch.setattr("app.api.retrieval.read_projection", scope)
    monkeypatch.setattr("app.api.retrieval.owner_limit", scope)
    monkeypatch.setattr("app.api.retrieval.search_documents", search)
    monkeypatch.setattr("app.api.retrieval.answer_question", ask)

    async def query_resources(*args):
        return configured()

    monkeypatch.setattr("app.api.retrieval.resources", query_resources)

    async def run():
        url = f"/api/v1/workspaces/{uuid4()}/{route}"
        headers = {"Content-Type": "application/json"}
        authorized = {**headers, "Authorization": "Bearer test"}
        payload = b'{"query":"risk"}'
        exact = payload.ljust(RETRIEVAL_BODY_LIMIT)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            for authorization in (headers, authorized):
                calls.clear()
                response = await client.post(
                    url, content=exact + b" ", headers=authorization
                )
                assert response.status_code == 413
                read = []

                async def chunks(read=read):
                    for chunk in (exact, b" ", b"never read"):
                        read.append(chunk)
                        yield chunk

                response = await client.post(
                    url, content=chunks(), headers=authorization
                )
                assert response.status_code == 413
                assert read == [exact, b" "]
                assert calls == []
            assert (
                await client.post(url, content=exact, headers=authorized)
            ).status_code == 200
            assert (
                await client.post(url, content=payload, headers=headers)
            ).status_code == 401
            assert (
                await client.post(url, json={"query": "x" * 1001}, headers=authorized)
            ).status_code == 422

    asyncio.run(run())
