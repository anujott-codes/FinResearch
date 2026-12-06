import asyncio
import socket
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
import uvicorn
from test_m6_research import eventually, research_worker
from test_research_api import provision, seed_facts
from test_research_graph import COMPARISON
from test_workspace_documents import register

from app.core.config import AuthSettings
from app.main import app
from app.schemas.retrieval import AnswerResponse

pytestmark = [pytest.mark.postgres, pytest.mark.m6]
__all__ = ["research_worker"]


@asynccontextmanager
async def live_api():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="error", timeout_graceful_shutdown=3, proxy_headers=False
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:

            async def started():
                return server.started

            await eventually(started)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", timeout=10
            ) as client:
                yield client
        finally:
            server.should_exit = True
            async with asyncio.timeout(8):
                await task


async def stream_type(response, kind):
    assert response.status_code == 200, await response.aread()
    assert response.headers["content-type"].startswith("text/event-stream")
    async for line in response.aiter_lines():
        if line == f"event: {kind}":
            return
    pytest.fail(f"Stream closed before {kind}")


def test_live_reconnect_and_progress_outage(research_worker, monkeypatch):
    control, _ = research_worker
    monkeypatch.setenv("M6_CONTROL_URL", "redis://127.0.0.1:1/11")

    async def run():
        async with live_api() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            _, base = await provision(client, owner)
            await seed_facts()
            control.write_text("hold")
            response = await client.post(
                f"{base}/research", headers=owner, json={"query": COMPARISON}
            )
            assert response.status_code == 202, response.text
            status_url = response.headers["location"]
            events_url = status_url + "/events"
            assert (await client.get(events_url, headers=foreign)).status_code == 404
            async with client.stream("GET", events_url, headers=owner) as stream:
                await stream_type(stream, "status")

            async def released():
                return app.state.active_streams == 0

            await eventually(released)
            async with client.stream("GET", events_url, headers=owner) as stream:
                assert stream.status_code == 200

                async def held():
                    return control.exists() and control.read_text() == "held"

                await eventually(held)
                control.write_text("")
                await stream_type(stream, "completed")
            saved = (await client.get(status_url, headers=owner)).json()
            assert saved["status"] == "completed"
            assert (
                await client.get(f"/api/v1/reports/{saved['report_id']}", headers=owner)
            ).json()["citations"]
            async with client.stream("GET", events_url, headers=owner) as stream:
                await stream_type(stream, "completed")

    asyncio.run(run())


def test_document_stream_cancel_and_result(m6_redis, monkeypatch):
    monkeypatch.setenv("DOCUMENT_QA_ENABLED", "true")
    monkeypatch.setenv("M6_STREAM_CAPACITY", "1")
    stopped = asyncio.Event()
    blocked = True

    async def answer(db, owner, workspace, body, clients, generator, progress=None):
        if progress is not None:
            await progress("retrieving")
        if blocked:
            try:
                await asyncio.Future()
            finally:
                stopped.set()
        return AnswerResponse(
            mode="hybrid",
            index_version=0,
            status="insufficient_evidence",
            statements=[],
            citations=[],
        )

    monkeypatch.setattr("app.api.retrieval.answer_question", answer)

    async def run():
        nonlocal blocked
        async with live_api() as client:
            user, owner = await register(client)
            _, base = await provision(client, owner)
            headers = {**owner, "Accept": "text/event-stream"}
            async with client.stream(
                "POST", f"{base}/query", headers=headers, json={"query": "risk"}
            ) as stream:
                lines = stream.aiter_lines()
                assert await anext(lines) == "event: progress"
                assert (
                    app.state.active_streams
                    == app.state.operations.m6_stream_capacity
                    == 1
                )
                async with client.stream(
                    "POST", f"{base}/query", headers=headers, json={"query": "risk"}
                ) as other:
                    assert other.status_code == 503
                await lines.aclose()
            async with asyncio.timeout(5):
                await stopped.wait()
            blocked = False
            response = await client.post(
                f"{base}/query", headers=headers, json={"query": "risk"}
            )
            assert "event: result" in response.text
            assert response.text.count("event: result") == 1
            rejected = await client.post(
                f"{base}/query",
                headers=headers,
                json={"query": "risk", "workflow": "research"},
            )
            assert rejected.status_code == 406
            json_response = await client.post(
                f"{base}/query",
                headers={**owner, "Accept": "text/event-stream;q=0"},
                json={"query": "risk"},
            )
            assert json_response.json()["status"] == "insufficient_evidence"
            settings = AuthSettings()
            now = datetime.now(UTC)
            token = jwt.encode(
                {
                    "sub": str(user),
                    "iss": settings.jwt_issuer,
                    "aud": settings.jwt_audience,
                    "iat": now - timedelta(seconds=5),
                    "exp": now - timedelta(seconds=1),
                },
                settings.signing_key,
                algorithm="HS256",
            )
            expired = await client.post(
                f"{base}/query",
                headers={**headers, "Authorization": f"Bearer {token}"},
                json={"query": "risk"},
            )
            assert expired.status_code == 401

    asyncio.run(run())


def test_open_stream_expires_and_releases_capacity(m6_redis, monkeypatch):
    monkeypatch.setenv("DOCUMENT_QA_ENABLED", "true")
    stopped = asyncio.Event()

    async def answer(db, owner, workspace, body, clients, generator, progress):
        await progress("retrieving")
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr("app.api.retrieval.answer_question", answer)

    async def run():
        async with live_api() as client:
            user, owner = await register(client)
            _, base = await provision(client, owner)
            settings = AuthSettings()
            now = datetime.now(UTC)
            token = jwt.encode(
                {
                    "sub": str(user),
                    "iss": settings.jwt_issuer,
                    "aud": settings.jwt_audience,
                    "iat": now,
                    "exp": now + timedelta(seconds=2),
                },
                settings.signing_key,
                algorithm="HS256",
            )
            headers = {
                "Accept": "text/event-stream",
                "Authorization": f"Bearer {token}",
            }
            response = await client.post(
                f"{base}/query", headers=headers, json={"query": "risk"}
            )
            assert response.status_code == 200
            assert (
                "event: progress" in response.text
                and "event: result" not in response.text
            )
            assert stopped.is_set()

            async def released():
                return app.state.active_streams == 0

            await eventually(released)

    asyncio.run(run())
