"""Prefork test entry point with a provider double and an explicit worker fault."""

import asyncio
import os
import signal
from contextlib import asynccontextmanager
from pathlib import Path

from test_research_graph import SelectionModel

from app.core.telemetry import CONTEXT
from app.workers import research_tasks
from app.workers.celery_app import app as celery_app

__all__ = ["celery_app"]
production_resources = research_tasks.worker_resources
production_graph = research_tasks.run_graph


async def controlled_graph(request, runtime):
    fault = Path(os.environ["M6_WORKER_CONTROL"])
    action = fault.read_text() if fault.exists() else ""
    run_id = (CONTEXT.get() or {}).get("run_id")
    if action == f"kill:{run_id}":
        fault.write_text("killed")
        os.kill(os.getpid(), signal.SIGKILL)
    if action == "hold":
        fault.write_text("held")
        while fault.read_text() == "held":
            await asyncio.sleep(0.025)
    return await production_graph(request, runtime)


@asynccontextmanager
async def fixture_resources(settings):
    async with production_resources(settings) as (_, _, control, cache):
        yield None, SelectionModel(), control, cache


research_tasks.worker_resources = fixture_resources
research_tasks.run_graph = controlled_graph
celery_app.conf.include = [*celery_app.conf.include, "m6_worker"]
