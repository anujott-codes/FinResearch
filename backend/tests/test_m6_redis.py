import asyncio
import gzip
import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import TypeAdapter
from sqlalchemy import delete, update
from test_research_api import provision, seed_facts, seed_risks
from test_retrieval_api import TestQuery
from test_workspace_documents import api_client, register

from app.ai.answers import GeminiAnswerGenerator
from app.ai.embeddings import GEMINI_DIMENSIONS, GeminiEmbedder
from app.ai.indexing import ChromaIndex
from app.ai.research_model import GeminiResearchModel
from app.core.config import OperationsSettings
from app.core.telemetry import EXPORTER, correlated, finish_tracing, phase, trace_client
from app.db.models import FinancialFact, FinancialRevision, ResearchRun, Workspace
from app.main import app
from app.services.cache import Cache, cache_key, redis_client
from app.services.financial_facts import persist_facts
from app.services.financial_lookup import FactKey, lookup_facts
from app.services.rate_limits import check_limits
from app.services.research_evidence import read_scope

pytestmark = [pytest.mark.postgres, pytest.mark.m6]


def test_rate_windows_and_outage(m6_redis):
    async def run():
        settings = OperationsSettings(m6_rate_limits_enabled=True)
        unique = f"test:{uuid4()}"
        async with (
            redis_client(settings.m6_control_url) as first,
            redis_client(settings.m6_control_url) as second,
        ):
            requests = [
                SimpleNamespace(
                    app=SimpleNamespace(
                        state=SimpleNamespace(operations=settings, control=redis)
                    )
                )
                for redis in (first, second)
            ]

            async def perform(index):
                try:
                    await check_limits(requests[index % 2], {unique: 5})
                except HTTPException as error:
                    assert error.status_code == 429
                    assert int(error.headers["Retry-After"]) > 0
                    return False
                return True

            assert (
                sum(await asyncio.gather(*(perform(index) for index in range(20)))) == 5
            )

        failing = OperationsSettings(
            m6_control_url="redis://127.0.0.1:1/11", m6_rate_limits_enabled=True
        )
        async with redis_client(failing.m6_control_url) as redis:
            request = SimpleNamespace(
                app=SimpleNamespace(
                    state=SimpleNamespace(operations=failing, control=redis)
                )
            )
            with pytest.raises(HTTPException, match="503"):
                await check_limits(request, {unique: 5})
            cache = Cache(redis)
            key = cache_key("test", unique)
            assert await cache.get(key, TypeAdapter(str)) is None
            await cache.put(key, TypeAdapter(str), "placeholder", 1)

    asyncio.run(run())


def test_financial_cache_revision_race_and_scope(m6_redis, monkeypatch):
    monkeypatch.setenv("M6_CACHE_ENABLED", "true")

    async def run():
        async with api_client() as client:
            owner_id, owner = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            cache = app.state.cache
            keys = {FactKey("MSFT", 2024, "revenue")}
            async with app.state.session_factory() as db:
                scope = await read_scope(db, owner_id, workspace)
                original = await lookup_facts(
                    db, owner_id, workspace, keys, scope.pairs, cache
                )
            amendment = "0000950170-24-999998"
            original_get = cache.get

            async def race(*args):
                existing = await original_get(*args)
                assert existing is not None
                monkeypatch.setattr(cache, "get", original_get)
                async with app.state.session_factory() as db, db.begin():
                    fact = await db.get(
                        FinancialFact, next(iter(original.facts.values())).fact_id
                    )
                    new = {
                        name: getattr(fact, name)
                        for name in (
                            "company_id",
                            "metric",
                            "taxonomy",
                            "concept",
                            "unit",
                            "period_start",
                            "period_end",
                            "fiscal_year",
                        )
                    }
                    new.update(
                        accession_number=amendment,
                        form="10-K/A",
                        value=fact.value + 1,
                        filed_date=fact.filed_date + timedelta(days=2),
                        provenance={
                            "filing_url": "https://www.sec.gov/Archives/edgar/data/789019/000095017024999998/amendment.htm"
                        },
                    )
                    await persist_facts(db, fact.company_id, fact.fiscal_year, [new])
                return existing

            try:
                monkeypatch.setattr(cache, "get", race)
                async with app.state.session_factory() as db:
                    amended = await lookup_facts(
                        db, owner_id, workspace, keys, scope.pairs, cache
                    )
                assert next(iter(amended.facts.values())).accession == amendment
                response = await client.patch(
                    base, headers=owner, json={"fiscal_years": [2022]}
                )
                assert response.status_code == 200
                direct = await client.post(
                    f"{base}/query",
                    headers=owner,
                    json={
                        "workflow": "research",
                        "query": "What was Microsoft's revenue in FY2024?",
                    },
                )
                assert direct.status_code == 200 and not direct.json()["facts"]
            finally:
                async with app.state.session_factory() as db, db.begin():
                    await db.execute(
                        delete(FinancialFact).where(
                            FinancialFact.accession_number == amendment
                        )
                    )
                    await db.execute(
                        update(FinancialRevision).values(
                            revision=FinancialRevision.revision + 1
                        )
                    )

    asyncio.run(run())


def test_rank_cache_revalidates_projection_and_payload(
    chroma_url, m6_redis, monkeypatch
):
    monkeypatch.setenv("M6_CACHE_ENABLED", "true")

    async def run():
        async with api_client() as client, httpx.AsyncClient(timeout=5) as http:
            _, owner = await register(client)
            workspace, base = await provision(client, owner)
            index = ChromaIndex(http, chroma_url)
            embedder = TestQuery()
            collection = await index.ensure_collection(
                workspace, embedder.identity, 3, None
            )
            try:
                vectors, _ = await seed_risks(workspace, collection)
                await index.upsert(
                    collection,
                    list(map(str, vectors)),
                    list(vectors.values()),
                    [{"test": True}] * len(vectors),
                )
                original = app.state.retrieval_resources
                app.state.retrieval_resources = replace(
                    original, clients=replace(original.clients, embedder=embedder)
                )
                query = {
                    "query": "risk",
                    "mode": "dense",
                    "filters": {"document_type": "sec_10k"},
                }
                url = f"{base}/documents/search"
                first = await client.post(url, headers=owner, json=query)
                second = await client.post(url, headers=owner, json=query)
                assert first.status_code == 200 and first.json() == second.json()
                assert len(embedder.calls) == 1
                redis = app.state.cache.redis
                keys = [
                    key
                    async for key in redis.scan_iter("finresearch:m6:cache:v1:rank:*")
                ]
                for key in keys:
                    await redis.set(key, b'["unknown"]', ex=1)
                repaired = await client.post(url, headers=owner, json=query)
                assert repaired.json() == first.json()
                assert len(embedder.calls) == 1
                async with app.state.session_factory() as db, db.begin():
                    row = await db.get(Workspace, workspace)
                    row.index_version += 1
                changed = await client.post(url, headers=owner, json=query)
                assert (
                    changed.json()["index_version"] == first.json()["index_version"] + 1
                )
                assert len(embedder.calls) == 2
            finally:
                await index.delete(workspace)

    asyncio.run(run())


@contextmanager
def collector():
    messages = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            messages.append(
                gzip.decompress(payload)
                if self.headers.get("Content-Encoding") == "gzip"
                else payload
            )
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", messages
        finally:
            server.shutdown()
            thread.join()


def test_optional_trace_export_allowlist(m6_redis, caplog):
    pytest.importorskip("langfuse")
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    def fixture_response(request):
        path = request.url.path
        if path.endswith(":countTokens"):
            return httpx.Response(200, json={"totalTokens": 12})
        if path.endswith(":batchEmbedContents"):
            return httpx.Response(
                200, json={"embeddings": [{"values": [1.0] * GEMINI_DIMENSIONS}]}
            )
        if "gemini-research-fixture" in path:
            body = {"intent": "financial"}
            metadata = {"promptTokenCount": 12, "candidatesTokenCount": 7}
        else:
            body = {"status": "insufficient_evidence", "statements": []}
            metadata = {"promptTokenCount": 0, "candidatesTokenCount": -1}
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps(body)}]},
                    }
                ],
                "usageMetadata": {**metadata, "input": "raw-provider-canary"},
            },
        )

    async def guard():
        pass

    async def run(url):
        settings = OperationsSettings(
            m6_trace_enabled=True,
            m6_trace_url=url,
            m6_trace_public_key=f"pk-lf-{uuid4()}",
            m6_trace_secret_key="sk-lf-test",
        )
        exporter = trace_client(settings)
        assert exporter is not None
        token = EXPORTER.set(exporter)
        try:
            with (
                correlated(
                    request_id="test-correlation",
                    email="email-canary",
                    question="private-text-canary",
                ),
                phase("test_phase"),
            ):
                with exporter.start_as_current_observation(
                    name="other-library", as_type="span", input="raw-provider-canary"
                ):
                    pass
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(fixture_response)
                ) as http:
                    research = GeminiResearchModel(
                        http, "sk-lf-test", "gemini-research-fixture"
                    )
                    answer = GeminiAnswerGenerator(
                        http, "sk-lf-test", "gemini-answer-fixture"
                    )
                    embedder = GeminiEmbedder(http, "sk-lf-test")
                    assert (
                        await research.plan({"question": "private-text-canary"}, guard)
                    ).intent == "financial"
                    assert (
                        await answer.generate("private-text-canary", [])
                    ).status == "insufficient_evidence"
                    assert (
                        len(await embedder.embed_query("private-text-canary"))
                        == GEMINI_DIMENSIONS
                    )
        finally:
            EXPORTER.reset(token)
            await finish_tracing(exporter, shutdown=True)

    with collector() as (url, messages):
        asyncio.run(run(url))
    assert messages
    spans = [
        span
        for blob in messages
        for resource in ExportTraceServiceRequest.FromString(blob).resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]
    by_name = {span.name: span for span in spans}
    assert set(by_name) == {
        "finresearch.test_phase",
        "finresearch.research_model_countTokens",
        "finresearch.research_model_generateContent",
        "finresearch.document_model_generateContent",
        "finresearch.embedding",
    }
    expected = {
        "finresearch.test_phase": {},
        "finresearch.research_model_countTokens": {"input_tokens": 12},
        "finresearch.research_model_generateContent": {
            "input_tokens": 12,
            "output_tokens": 7,
        },
        "finresearch.document_model_generateContent": {"input_tokens": 0},
        "finresearch.embedding": {},
    }
    for name, counts in expected.items():
        actual = {
            attribute.key.rsplit(".", 1)[-1]: json.loads(attribute.value.string_value)
            for attribute in by_name[name].attributes
            if attribute.key.endswith((".input_tokens", ".output_tokens"))
        }
        assert actual == counts
        if name != "finresearch.test_phase":
            assert (
                by_name[name].parent_span_id
                == by_name["finresearch.test_phase"].span_id
            )
    assert b"test-correlation" in b"".join(messages)
    for canary in (
        "email-canary",
        "private-text-canary",
        "raw-provider-canary",
        "sk-lf-test",
    ):
        assert canary.encode() not in b"".join(messages)
        assert canary not in caplog.text


def test_observation_update_failure_preserves_provider_response(caplog):
    class BrokenExporter:
        @contextmanager
        def start_as_current_observation(self, **kwargs):
            yield self

        def update(self, *, metadata):
            raise RuntimeError("private exporter failure")

    async def run():
        def response(request):
            return httpx.Response(200, json={"totalTokens": 12})

        token = EXPORTER.set(BrokenExporter())
        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(response)
            ) as http:
                answer = GeminiAnswerGenerator(http, "fixture-key", "gemini-fixture")
                assert await answer.count("private prompt", []) == 12
        finally:
            EXPORTER.reset(token)

    caplog.set_level("INFO", logger="finresearch.operations")
    asyncio.run(run())
    assert "trace_unavailable" in caplog.text
    assert '"input_tokens": 12' in caplog.text
    assert "private exporter failure" not in caplog.text


def test_login_proxy_headers_and_limiter_outage(m6_redis, monkeypatch):
    from app.core import security

    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            _, base = await provision(client, owner)
            app.state.operations.m6_rate_limits_enabled = True
            app.state.operations.m6_login_ip_limit = 1
            app.state.operations.m6_login_account_limit = 10
            calls = 0
            original = security.verify_password

            async def verify(*args):
                nonlocal calls
                calls += 1
                return await original(*args)

            monkeypatch.setattr(security, "verify_password", verify)
            key = f"finresearch:m6:limit:login:ip:{sha256(b'127.0.0.1').hexdigest()}"
            await app.state.control.delete(key)
            for index, expected in enumerate((401, 429)):
                response = await client.post(
                    "/api/v1/auth/login",
                    headers={"X-Forwarded-For": f"192.0.2.{index + 10}"},
                    json={
                        "email": f"{uuid4()}@example.com",
                        "password": "Dedicated fixture login password",
                    },
                )
                assert response.status_code == expected
            assert calls == 1

            async def no_publish(*args):
                pass

            monkeypatch.setattr("app.api.research.dispatch", no_publish)
            from test_research_graph import COMPARISON

            admission = await client.post(
                f"{base}/research", headers=owner, json={"query": COMPARISON}
            )
            assert admission.status_code == 202
            control = app.state.control
            settings = OperationsSettings(m6_control_url="redis://127.0.0.1:1/11")
            try:
                async with redis_client(settings.m6_control_url) as redis:
                    app.state.control = redis
                    rejected = await client.post(
                        f"{base}/research", headers=owner, json={"query": COMPARISON}
                    )
                    assert (
                        rejected.status_code == 503
                        and rejected.json()["detail"]["code"] == "limiter_unavailable"
                    )
                    assert (
                        await client.get(admission.headers["Location"], headers=owner)
                    ).status_code == 200
            finally:
                app.state.control = control
                await control.delete(key)
                async with app.state.session_factory() as db, db.begin():
                    from uuid import UUID

                    await db.execute(
                        delete(ResearchRun).where(
                            ResearchRun.id == UUID(admission.json()["run_id"])
                        )
                    )

    asyncio.run(run())
