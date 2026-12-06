import asyncio
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Thread
from time import perf_counter
from typing import Protocol
from uuid import uuid4

from starlette.datastructures import MutableHeaders

from app.core.config import OperationsSettings

LOGGER = logging.getLogger("finresearch.operations")
CONTEXT: ContextVar[dict[str, str | int] | None] = ContextVar(
    "operations_context", default=None
)
EXPORTER: ContextVar[object | None] = ContextVar("operations_exporter", default=None)


def enable_local_logging() -> None:
    if not LOGGER.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)


FIELDS = frozenset(
    {
        "request_id",
        "workspace_id",
        "run_id",
        "job_id",
        "attempt",
        "generation",
        "phase",
        "duration_ms",
        "queue_ms",
        "run_ms",
        "cache",
        "outcome",
        "error_code",
        "status_code",
        "model",
        "input_tokens",
        "output_tokens",
    }
)


class Observation(Protocol):
    def update(self, *, metadata: dict[str, str | int | float]) -> object: ...


@contextmanager
def correlated(**fields):
    token = CONTEXT.set({**(CONTEXT.get() or {}), **fields})
    try:
        yield
    finally:
        CONTEXT.reset(token)


def record(event: str, **fields) -> None:
    values = {
        key: value
        for key, value in ((CONTEXT.get() or {}) | fields).items()
        if key in FIELDS and isinstance(value, (str, int, float))
    }
    LOGGER.info(json.dumps({"event": event, **values}), extra=values)


@contextmanager
def phase(name: str):
    start = perf_counter()
    observation = None
    exporter = EXPORTER.get()
    if exporter is not None:
        try:
            context = exporter.start_as_current_observation(
                name=f"finresearch.{name}",
                as_type="span",
                metadata={
                    key: value
                    for key, value in (CONTEXT.get() or {}).items()
                    if key in FIELDS and value is not None
                },
            )
            observation = context.__enter__()
        except Exception:  # noqa: BLE001
            record("trace_unavailable")
    outcome = "ok"
    try:
        yield observation
    except BaseException:
        outcome = "interrupted"
        raise
    finally:
        record(
            "phase",
            phase=name,
            duration_ms=round((perf_counter() - start) * 1000, 2),
            outcome=outcome,
        )
        if observation is not None:
            try:
                observation.update(
                    metadata={
                        "duration_ms": round((perf_counter() - start) * 1000, 2),
                        "outcome": outcome,
                    }
                )
            except Exception:  # noqa: BLE001
                record("trace_unavailable")
            try:
                context.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                record("trace_unavailable")


def trace_client(settings: OperationsSettings):
    if not settings.m6_trace_enabled:
        return None
    if not (
        settings.m6_trace_url
        and settings.m6_trace_public_key.get_secret_value()
        and settings.m6_trace_secret_key.get_secret_value()
    ):
        record("trace_unavailable")
        return None
    try:
        from langfuse import Langfuse
        from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
        from opentelemetry.sdk.trace import TracerProvider

        def mask(*, params):
            return MaskOtelSpansResult(
                span_patches={
                    identifier: OtelSpanPatch(
                        delete_attributes=tuple(
                            key
                            for key in span.attributes
                            if key != "langfuse.observation.type"
                            and (
                                not key.startswith("langfuse.observation.metadata.")
                                or key.rsplit(".", 1)[-1] not in FIELDS
                            )
                        )
                    )
                    for identifier, span in params.spans.items()
                }
            )

        return Langfuse(
            public_key=settings.m6_trace_public_key.get_secret_value(),
            secret_key=settings.m6_trace_secret_key.get_secret_value(),
            base_url=settings.m6_trace_url,
            timeout=1,
            flush_interval=1,
            tracer_provider=TracerProvider(shutdown_on_exit=False),
            should_export_span=lambda span: span.name.startswith("finresearch."),
            mask_otel_spans=mask,
        )
    except Exception:  # noqa: BLE001
        record("trace_unavailable")
        return None


async def finish_tracing(client, *, shutdown: bool) -> None:
    if client is None:
        return
    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def finish():
        try:
            if shutdown:
                client.shutdown()
            else:
                client.flush()
        except Exception:  # noqa: BLE001
            record("trace_unavailable")
        finally:
            if not loop.is_closed():
                loop.call_soon_threadsafe(done.set)

    Thread(target=finish, name="finresearch-trace-finish", daemon=True).start()
    try:
        async with asyncio.timeout(2):
            await done.wait()
    except TimeoutError:
        record("trace_shutdown_timeout")


def usage(
    phase_name: str,
    model: str,
    payload: dict,
    observation: Observation | None,
    *,
    count_only: bool = False,
) -> None:
    metadata = payload.get("usageMetadata")
    counts = {
        name: metadata[key]
        for name, key in (
            ("input_tokens", "promptTokenCount"),
            ("output_tokens", "candidatesTokenCount"),
        )
        if isinstance(metadata, dict)
        and type(metadata.get(key)) is int
        and metadata[key] >= 0
    }
    total = payload.get("totalTokens")
    if count_only and type(total) is int and total >= 0:
        counts["input_tokens"] = total
    if counts:
        record("provider_usage", phase=phase_name, model=model, **counts)
    if observation is not None:
        try:
            observation.update(metadata={"model": model, **counts})
        except Exception:  # noqa: BLE001
            record("trace_unavailable")


class RequestTelemetry:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4()
        scope.setdefault("state", {})["request_id"] = request_id
        start = perf_counter()

        async def response(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = str(request_id)
                record(
                    "request",
                    status_code=message["status"],
                    duration_ms=round((perf_counter() - start) * 1000, 2),
                )
            await send(message)

        exporter = getattr(scope["app"].state, "trace_client", None)
        token = EXPORTER.set(exporter)
        try:
            with correlated(request_id=str(request_id)):
                await self.app(scope, receive, response)
        finally:
            EXPORTER.reset(token)
