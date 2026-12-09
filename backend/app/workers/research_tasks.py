import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import UUID

import asyncpg
from redis.exceptions import RedisError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.ai.research_graph import ResearchRuntime, run_graph
from app.core.config import OperationsSettings
from app.core.telemetry import (
    EXPORTER,
    correlated,
    finish_tracing,
    phase,
    record,
    trace_client,
)
from app.db.session import standalone_sessions
from app.schemas.research import ResearchProgress
from app.services.cache import Cache, redis_client
from app.services.research_errors import (
    InvalidResearchOutput,
    ResearchProviderRejected,
    ResearchRouteMismatch,
    ResearchUnavailable,
)
from app.services.research_evidence import research_narrative
from app.services.research_resources import research_resources
from app.services.research_runs import (
    ATTEMPT_SECONDS,
    HARD_LIMIT,
    Delivery,
    LostClaim,
    claim,
    complete,
    record_failure,
)
from app.services.retrieval_errors import CorpusChanged, CorpusTooLarge
from app.services.workspaces import WorkspaceNotFound
from app.workers.celery_app import app
from app.workers.research_publishing import TASK, progress_channel


@asynccontextmanager
async def worker_resources(settings):
    async with AsyncExitStack() as stack:
        cache = None
        if settings.m6_cache_enabled:
            cache = Cache(
                await stack.enter_async_context(redis_client(settings.m6_cache_url))
            )
        control = await stack.enter_async_context(redis_client(settings.m6_control_url))
        retrieval, model = await stack.enter_async_context(research_resources(cache))
        yield retrieval, model, control, cache


async def execute(delivery: Delivery) -> None:
    settings = OperationsSettings()
    async with standalone_sessions() as sessions:
        async with sessions() as db, asyncio.timeout(10):
            context = await claim(db, delivery)
        if context is None:
            return
        with correlated(
            run_id=str(delivery.run_id),
            workspace_id=str(context.scope.workspace_id),
            request_id=str(context.request_id) if context.request_id else None,
            generation=delivery.generation,
            attempt=context.attempts,
        ):
            record(
                "research_claimed",
                queue_ms=round(
                    (context.started_at - context.created_at).total_seconds() * 1000, 2
                ),
            )
            exporter = trace_client(settings)
            token = EXPORTER.set(exporter)
            try:
                await run_claim(sessions, context, settings)
            finally:
                EXPORTER.reset(token)
                await finish_tracing(exporter, shutdown=False)


async def run_claim(sessions, context, settings) -> None:
    deadline = asyncio.get_running_loop().time() + ATTEMPT_SECONDS
    try:
        with phase("research_attempt"):
            async with (
                asyncio.timeout_at(deadline),
                worker_resources(settings) as resources,
            ):
                retrieval, model, control, cache = resources

                async def progress(stage: str) -> None:
                    event = ResearchProgress(
                        stage=stage, generation=context.delivery.generation
                    )
                    try:
                        await control.publish(
                            progress_channel(context.delivery.run_id),
                            event.model_dump_json(),
                        )
                    except RedisError:
                        record("research_progress_unavailable")

                runtime = ResearchRuntime(
                    context.scope,
                    sessions,
                    retrieval.clients if retrieval else None,
                    model,
                    asyncio.Semaphore(2),
                    True,
                    progress,
                    cache,
                )
                state = await run_graph(context.request, runtime)
                await progress("verifying")
                if model is not None and state["documents"].excerpts:
                    state["narrative"] = await research_narrative(
                        sessions,
                        context.scope,
                        context.request.query,
                        state["targets"],
                        state["documents"].excerpts,
                        model,
                        seconds=min(
                            20, deadline - asyncio.get_running_loop().time() - 8
                        ),
                    )
                async with sessions() as db:
                    await progress("saving")
                    completed = await complete(db, context, runtime, state)
                record(
                    "research_finished",
                    outcome=completed.outcome if completed else "failed",
                    run_ms=round(
                        (completed.completed_at - context.created_at).total_seconds()
                        * 1000,
                        2,
                    )
                    if completed
                    else None,
                )
        return
    except (LostClaim, WorkspaceNotFound):
        return
    except ResearchRouteMismatch as error:
        code, retryable = error.code, False
    except ResearchProviderRejected:
        code, retryable = "dependency_unavailable", False
    except (InvalidResearchOutput, CorpusTooLarge):
        code, retryable = "invalid_research_output", False
    except (
        ResearchUnavailable,
        CorpusChanged,
        OperationalError,
        PoolTimeout,
        asyncpg.PostgresConnectionError,
        OSError,
        TimeoutError,
    ):
        code, retryable = "dependency_unavailable", True
    except Exception:  # noqa: BLE001
        code, retryable = "internal_error", False
    async with sessions() as db, asyncio.timeout(10):
        await record_failure(db, context.delivery, code, retryable)
    record("research_attempt_failed", error_code=code)


@app.task(name=TASK, time_limit=HARD_LIMIT)
def research(run_id: str, generation: int) -> None:
    try:
        asyncio.run(execute(Delivery(UUID(run_id), generation)))
    except LostClaim:
        return
    except Exception:  # noqa: BLE001
        record("research_delivery_interrupted", run_id=run_id)
