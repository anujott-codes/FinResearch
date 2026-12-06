"""Opt-in fixture measurement using the real ASGI service and queue."""

import asyncio
import json
import logging
import os
import platform
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from test_m6_research import eventually, research_worker
from test_m6_streaming import live_api
from test_research_api import provision, seed_facts, seed_risks
from test_retrieval_api import TestQuery
from test_workspace_documents import register

from app.ai.indexing import ChromaIndex
from app.ai.measurement import (
    distribution,
    iter_log,
    read_requests,
    report_requests,
    telemetry_summary,
)
from app.main import app

pytestmark = [pytest.mark.postgres, pytest.mark.m6]
__all__ = ["research_worker"]


@pytest.mark.skipif(
    not os.getenv("M6_MEASUREMENT_OUTPUT"), reason="opt-in measured fixture run"
)
def test_fixture_measurement(chroma_url, research_worker, monkeypatch, caplog):
    monkeypatch.setenv("M6_CACHE_ENABLED", "true")
    _, worker_log = research_worker
    caplog.set_level(logging.INFO, logger="finresearch.operations")

    async def run():
        async with live_api() as client, httpx.AsyncClient(timeout=5) as http:
            _, owner = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            embedder = TestQuery()
            index = ChromaIndex(http, chroma_url)
            collection = await index.ensure_collection(
                workspace, embedder.identity, embedder.dimensions, None
            )
            try:
                vectors, _ = await seed_risks(workspace, collection)
                await index.upsert(
                    collection,
                    list(map(str, vectors)),
                    list(vectors.values()),
                    [{"test": True}] * len(vectors),
                )
                real_cache = app.state.cache
                resources = app.state.retrieval_resources
                result = {
                    "machine": platform.platform(),
                    "python": platform.python_version(),
                    "reads": {},
                    "reports": [],
                }
                expected = None
                for condition in ("disabled", "cold", "warm"):
                    active = real_cache if condition != "disabled" else None
                    app.state.cache = active
                    app.state.retrieval_resources = replace(
                        resources,
                        clients=replace(
                            resources.clients, cache=active, embedder=embedder
                        ),
                    )
                    if condition != "cold":
                        await read_requests(client, base, owner, 1)
                    ids = set()
                    if condition == "cold":
                        # The disposable benchmark Redis uses dedicated keys. Cache
                        # cleanup runs before, and outside, each timed sample.
                        measurements = {"financial": [], "document_search": []}
                        for _ in range(30):
                            keys = [
                                key
                                async for key in real_cache.redis.scan_iter(
                                    "finresearch:m6:cache:v1:*"
                                )
                            ]
                            if keys:
                                await real_cache.redis.delete(*keys)
                            durations, observed, output = await read_requests(
                                client, base, owner, 1
                            )
                            for label, samples in durations.items():
                                measurements[label].append(samples["p50_ms"])
                            ids.update(observed)
                            assert output == expected
                        latency = {
                            label: distribution(samples)
                            for label, samples in measurements.items()
                        }
                    else:
                        latency, ids, output = await read_requests(
                            client, base, owner, 30
                        )
                        if expected is None:
                            expected = output
                        assert output == expected
                    events = [
                        json.loads(log.getMessage())
                        for log in caplog.records
                        if log.name == "finresearch.operations"
                    ]
                    result["reads"][condition] = {
                        "latencies": latency,
                        **telemetry_summary(events, ids, set()),
                    }
                for concurrency in (1, 4):
                    metrics, runs = await report_requests(
                        client, base, owner, 12, concurrency
                    )

                    async def run_summary(run_ids=runs):
                        summary = telemetry_summary(
                            iter_log([worker_log]), set(), run_ids
                        )
                        return summary if summary["total_run"]["n"] == 12 else None

                    assert metrics["outcomes"] == {"completed": 12}
                    result["reports"].append(
                        {**metrics, **await eventually(run_summary)}
                    )
                assert result["reads"]["warm"]["counts"].get("embed_query", 0) == 0
                assert result["reads"]["warm"]["counts"].get("rank_documents", 0) == 0
                assert result["reads"]["warm"]["counts"].get("financial_lookup", 0) == 0
                Path(os.environ["M6_MEASUREMENT_OUTPUT"]).write_text(
                    json.dumps(result, indent=2) + "\n"
                )
            finally:
                await index.delete(workspace)

    asyncio.run(run())
