import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from time import time

from pydantic import BaseModel
from starlette.responses import JSONResponse, Response

from app.core.telemetry import record


def event(name: str, payload: BaseModel) -> bytes:
    return f"event: {name}\ndata: {payload.model_dump_json()}\n\n".encode()


class EventStream(Response):
    media_type = "text/event-stream"

    def __init__(
        self,
        state,
        expires_at: float,
        seconds: int,
        events: AsyncIterator[bytes],
        *,
        vary: str | None = None,
    ):
        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        if vary:
            headers["Vary"] = vary
        super().__init__(headers=headers)
        # The response body is produced incrementally.
        del self.headers["content-length"]
        self.state = state
        self.expires_at = expires_at
        self.seconds = seconds
        self.events = events

    async def __call__(self, scope, receive, send) -> None:
        if self.state.active_streams >= self.state.operations.m6_stream_capacity:
            await self.events.aclose()
            await JSONResponse(
                {"detail": {"code": "stream_capacity"}},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return
        if self.expires_at <= time():
            await self.events.aclose()
            await JSONResponse(
                {"detail": "Invalid access token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        self.state.active_streams += 1

        async def disconnect():
            while (await receive())["type"] != "http.disconnect":
                pass

        async def write(message):
            async with asyncio.timeout(5):
                await send(message)

        async def serve():
            await write(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": self.raw_headers,
                }
            )
            try:
                async with asyncio.timeout(
                    min(self.seconds, max(0, self.expires_at - time()))
                ):
                    async with aclosing(self.events):
                        async for chunk in self.events:
                            await write(
                                {
                                    "type": "http.response.body",
                                    "body": chunk,
                                    "more_body": True,
                                }
                            )
            except TimeoutError:
                record("stream_closed")
            await write({"type": "http.response.body", "body": b"", "more_body": False})

        reader = asyncio.create_task(disconnect())
        writer = asyncio.create_task(serve())
        try:
            done, _ = await asyncio.wait(
                {reader, writer}, return_when=asyncio.FIRST_COMPLETED
            )
            if writer in done:
                try:
                    writer.result()
                except (TimeoutError, OSError):
                    record("stream_closed")
        finally:
            for task in (reader, writer):
                task.cancel()
            await asyncio.gather(reader, writer, return_exceptions=True)
            await self.events.aclose()
            self.state.active_streams -= 1
