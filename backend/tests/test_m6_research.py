import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from test_research_api import provision, seed_facts
from test_research_graph import COMPARISON
from test_workspace_documents import api_client, register

from app.db.models import Report, ResearchRun
from app.main import app
from app.services.research_runs import Delivery, LostClaim, record_failure
from app.workers import research_publishing, research_reconcile
from app.workers.celery_app import app as celery_app

pytestmark = [pytest.mark.postgres, pytest.mark.m6]


@pytest.fixture
def research_worker(m6_redis, monkeypatch, tmp_path):
    monkeypatch.setattr(celery_app.conf, "broker_url", m6_redis)
    control = tmp_path / "worker-control"
    log = tmp_path / "worker.log"
    with log.open("wb") as output:
        worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "m6_worker:celery_app",
                "worker",
                "-Q",
                "finresearch_research",
                "--pool=prefork",
                "--concurrency=1",
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
            ],
            env={
                **os.environ,
                "PYTHONPATH": str(Path(__file__).parent),
                "M6_WORKER_CONTROL": str(control),
            },
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            yield control, log
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)


async def eventually(check, timeout=20):
    async with asyncio.timeout(timeout):
        while not (value := await check()):
            await asyncio.sleep(0.05)
        return value


def test_standalone_reconciler_logs_sanitized_scan_outage():
    program = """
import asyncio
import sys
from unittest.mock import AsyncMock, patch

from app.workers import research_reconcile

sys.argv = ["research_reconcile", "--watch"]
with (
    patch.object(research_reconcile, "reconcile",
                 AsyncMock(side_effect=RuntimeError("private scan failure"))),
    patch.object(research_reconcile.asyncio, "sleep",
                 AsyncMock(side_effect=asyncio.CancelledError)),
):
    try:
        research_reconcile.main()
    except asyncio.CancelledError:
        pass
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert [
        json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")
    ] == [{"event": "research_reconcile_unavailable"}]
    assert "private scan failure" not in result.stderr


def test_real_delivery_publish_recovery_and_expired_claim(research_worker, monkeypatch):
    control, log = research_worker

    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            headers = {**owner, "Idempotency-Key": "find-research-on-retry"}
            payload = {"query": COMPARISON, "filters": {"companies": ["AAPL", "MSFT"]}}
            with monkeypatch.context() as patch:
                patch.setattr(celery_app.conf, "broker_url", "redis://127.0.0.1:1/10")
                replies = await asyncio.gather(
                    *(
                        client.post(f"{base}/research", headers=headers, json=payload)
                        for _ in range(2)
                    )
                )
            assert all(response.status_code == 202 for response in replies), [
                r.text for r in replies
            ]
            assert replies[0].json() == replies[1].json()
            url = replies[0].headers["location"]
            run_id = UUID(replies[0].json()["run_id"])
            control.write_text(f"kill:{run_id}")
            assert (await client.get(url, headers=foreign)).status_code == 404
            changed = await client.post(
                f"{base}/research", headers=headers, json={**payload, "top_k": 3}
            )
            assert changed.status_code == 409
            async with app.state.session_factory() as db:
                entry = await db.get(ResearchRun, run_id)
                assert entry.status == "queued" and entry.published_at is None
            assert await research_reconcile.reconcile() >= 1

            async def killed():
                return control.exists() and control.read_text() == "killed"

            await eventually(killed)
            async with app.state.session_factory() as db, db.begin():
                entry = await db.get(ResearchRun, run_id)
                assert entry.status == "running" and entry.attempts == 1
                entry.lease_until = await db.scalar(
                    select(func.clock_timestamp() - text("interval '1 second'"))
                )
            await research_reconcile.reconcile()
            async with app.state.session_factory() as db, db.begin():
                entry = await db.get(ResearchRun, run_id)
                assert entry.status == "queued" and entry.generation == 2
                entry.next_attempt_at = await db.scalar(select(func.clock_timestamp()))
            async with app.state.session_factory() as db:
                with pytest.raises(LostClaim):
                    await record_failure(
                        db, Delivery(run_id, 1), "internal_error", False
                    )
            await research_reconcile.reconcile()
            assert await asyncio.to_thread(
                research_publishing.publish, Delivery(run_id, 2)
            )

            async def completed():
                response = await client.get(url, headers=owner)
                assert response.status_code == 200, response.text
                result = response.json()
                assert result["status"] != "failed", result
                return result if result["status"] == "completed" else None

            saved = await eventually(completed)
            report = await client.get(
                f"/api/v1/reports/{saved['report_id']}", headers=owner
            )
            assert report.status_code == 200 and report.json()["citations"]
            async with app.state.session_factory() as db:
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(Report)
                        .where(Report.research_run_id == run_id)
                    )
                    == 1
                )
                row = await db.get(ResearchRun, run_id)
                assert row.attempts == 2 and row.workspace_id == workspace
            assert "Task finresearch.research" in log.read_text()

    asyncio.run(run())


def test_attempt_exhaustion_and_scope_change(m6_redis, monkeypatch):
    from app.services.research_runs import claim

    async def defer(*args):
        pass

    monkeypatch.setattr("app.api.research.dispatch", defer)

    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            workspace, base = await provision(client, owner)
            first = await client.post(
                f"{base}/research", headers=owner, json={"query": COMPARISON}
            )
            assert first.status_code == 202
            run_id = UUID(first.json()["run_id"])
            for generation in (1, 2, 3):
                delivery = Delivery(run_id, generation)
                async with app.state.session_factory() as db, db.begin():
                    row = await db.get(ResearchRun, run_id)
                    row.next_attempt_at = await db.scalar(
                        select(func.clock_timestamp())
                    )
                async with app.state.session_factory() as db:
                    assert await claim(db, delivery) is not None
                    await record_failure(
                        db, delivery, "dependency_unavailable", retryable=True
                    )
            status = (await client.get(first.headers["Location"], headers=owner)).json()
            assert (
                status["status"] == "failed"
                and status["error"]["code"] == "attempts_exhausted"
            )

            second = await client.post(
                f"{base}/research", headers=owner, json={"query": COMPARISON}
            )
            assert second.status_code == 202
            assert (
                await client.patch(base, headers=owner, json={"fiscal_years": [2024]})
            ).status_code == 200
            async with app.state.session_factory() as db:
                assert (
                    await claim(db, Delivery(UUID(second.json()["run_id"]), 1)) is None
                )
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(Report)
                        .join(ResearchRun)
                        .where(ResearchRun.workspace_id == workspace)
                    )
                    == 0
                )
            status = (
                await client.get(second.headers["Location"], headers=owner)
            ).json()
            assert (
                status["status"] == "failed"
                and status["error"]["code"] == "scope_changed"
            )

    asyncio.run(run())
