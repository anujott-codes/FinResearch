"""Runnable fixture adapters for the isolated browser-demo image."""

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx
from m3_support import MANIFEST, TestEmbedder, fixture_response

from app import main
from app.ai.research_intent import risk_heading
from app.api.dependencies import get_storage_factory
from app.schemas.research import ExcerptSelection, NarrativeDraft, NarrativeReview, Plan
from app.schemas.retrieval import GeneratedAnswer
from app.services.sec import SECClient
from app.services.storage import StorageUnavailable, open_storage
from app.workers import research_tasks, tasks
from app.workers.celery_app import app as celery_app

if os.getenv("APP_ENV") != "local" or os.getenv("M7_FIXTURE_MODE") != "1":
    raise RuntimeError("The fixture entry point is only for the isolated local demo")

app = main.app
__all__ = ["app", "celery_app"]
production_resources = main.research_resources
production_worker_clients = tasks.worker_clients
production_worker_resources = research_tasks.worker_resources
production_graph = research_tasks.run_graph


class FixtureQueryEmbedder(TestEmbedder):
    query_version = "fixture-query:v1"

    async def embed_query(self, query: str) -> list[float]:
        vectors = await self.embed([query], "Query")
        return vectors[0]


async def demo_sec_response(request: httpx.Request) -> httpx.Response:
    response = fixture_response(request)
    if response.headers.get("content-type") != "text/html":
        return response
    control = Path("/tmp/finresearch-demo-ingestion-control")
    if control.exists():
        control.write_text("held")
        async with asyncio.timeout(45):
            while control.exists() and control.read_text() == "held":
                await asyncio.sleep(0.1)
    year = next(row["year"] for row in MANIFEST if row["url"] == str(request.url))
    marker = (
        f'<h2 id="risk-factors">Item 1A. Risk Factors</h2>'
        f"<p>Synthetic FY{year} fixture risk: service disruptions may interrupt operations.</p>"
    )
    return httpx.Response(
        200,
        text=response.text.replace(
            '<h2 id="financial-statements">', marker + '<h2 id="financial-statements">'
        ),
        headers={"content-type": "text/html"},
    )


class FixtureStorage:
    def __init__(self, storage):
        self.storage = storage

    async def put(self, key, stream, size, content_type):
        await self.storage.put(key, stream, size, content_type)

    async def delete(self, key):
        control = Path("/tmp/finresearch-demo-delete-control")
        if control.exists() and key.startswith(
            f"workspaces/{control.read_text().strip()}/"
        ):
            raise StorageUnavailable
        await self.storage.delete(key)

    async def get(self, key, maximum):
        return await self.storage.get(key, maximum)


@asynccontextmanager
async def fixture_storage():
    async with open_storage() as storage:
        yield FixtureStorage(storage)


class FixtureAnswer:
    async def count(self, question, context):
        return 200

    async def generate(self, question, context):
        risk_question = "risk" in question.casefold()
        for passage in context:
            if risk_question and not risk_heading(passage.section):
                continue
            quote = next(
                (
                    line.strip()[:160]
                    for line in passage.text.splitlines()
                    if len(line.strip()) > 30
                    and (not risk_question or "risk" in line.casefold())
                ),
                None,
            )
            if quote is not None:
                break
        else:
            return GeneratedAnswer(status="insufficient_evidence", statements=[])
        return GeneratedAnswer(
            status="answered",
            statements=[
                {
                    "text": quote,
                    "supports": [{"evidence_id": passage.evidence_id, "quote": quote}],
                }
            ],
        )


class FixtureResearch:
    async def plan(self, payload, guard):
        await guard()
        question = payload["question"].lower()
        if "compare" in question:
            return Plan(
                intent="comparative",
                companies=["AAPL", "MSFT"],
                years=[2022, 2023, 2024],
                metrics=[
                    "revenue",
                    "revenue_yoy",
                    "net_profit_margin",
                    "operating_margin",
                ],
                risks=True,
            )
        return Plan(intent="qualitative", companies=["MSFT"], years=[2024], risks=True)

    async def draft(self, payload, guard):
        await guard()
        return NarrativeDraft(
            claims=[
                {
                    "text": "The company discloses potential operational interruptions from service disruptions.",
                    "excerpt_ids": [item["id"]],
                }
                for item in payload["excerpts"]
                if "service disruptions" in item["text"]
            ][:8]
        )

    async def review(self, payload, guard):
        await guard()
        return NarrativeReview(accepted_ids=[item["id"] for item in payload["claims"]])

    async def select(self, payload, guard):
        await guard()
        return ExcerptSelection(
            choices=[
                {
                    "target_id": item["target_id"],
                    "excerpt_ids": [item["candidates"][0]["id"]],
                }
                for item in payload["targets"]
                if item["candidates"]
            ]
        )


def fixture_retrieval(retrieval):
    return replace(
        retrieval,
        clients=replace(retrieval.clients, embedder=FixtureQueryEmbedder()),
        generator=FixtureAnswer(),
    )


@asynccontextmanager
async def api_resources(cache):
    async with production_resources(cache) as (retrieval, _):
        yield fixture_retrieval(retrieval), FixtureResearch()


@asynccontextmanager
async def ingestion_resources(settings):
    async with (
        production_worker_clients(settings) as clients,
        httpx.AsyncClient(transport=httpx.MockTransport(demo_sec_response)) as http,
    ):
        yield replace(
            clients,
            sec=SECClient(http, clients.sec.redis, settings.sec_user_agent),
            embedder=TestEmbedder(),
        )


@asynccontextmanager
async def research_resources(settings):
    async with production_worker_resources(settings) as (retrieval, _, control, cache):
        yield fixture_retrieval(retrieval), FixtureResearch(), control, cache


async def controlled_graph(request, runtime):
    control = Path(os.environ["M7_WORKER_CONTROL"])
    if control.exists():
        control.write_text("held")
        async with asyncio.timeout(45):
            while control.exists() and control.read_text() == "held":
                await asyncio.sleep(0.1)
    return await production_graph(request, runtime)


main.research_resources = api_resources
tasks.worker_clients = ingestion_resources
research_tasks.worker_resources = research_resources
research_tasks.run_graph = controlled_graph
celery_app.conf.include = [*celery_app.conf.include, "m7_demo"]

app.dependency_overrides[get_storage_factory] = lambda: fixture_storage
