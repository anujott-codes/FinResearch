import asyncio
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import func, select
from test_research_api import provision, seed_facts, seed_risks
from test_workspace_documents import api_client, register

from alembic import command
from app.db.models import DocumentChunk, FinancialFact, Workspace
from app.main import app

pytestmark = [pytest.mark.postgres, pytest.mark.research]


def test_seeded_m4_data_survives_research_downgrade_and_upgrade(auth_env):
    config = Config("alembic.ini")
    prior = "0004_data_ingestion_facts"

    async def seed():
        async with api_client() as client:
            _, owner = await register(client)
            workspace, _ = await provision(client, owner)
            await seed_facts()
            vectors, _ = await seed_risks(workspace, uuid4())
            return workspace, next(iter(vectors))

    async def check(workspace, chunk):
        async with api_client(), app.state.session_factory() as db:
            assert (await db.get(Workspace, workspace)).index_version == 1
            assert (await db.get(DocumentChunk, chunk)).locator == {
                "anchor": "risk-factors"
            }
            assert (
                await db.scalar(select(func.count()).select_from(FinancialFact)) >= 30
            )

    # Seed through the current ORM, then check the same data at the historical
    # revision before and after the upgrade.
    workspace, chunk = asyncio.run(seed())
    try:
        command.downgrade(config, prior)
        asyncio.run(check(workspace, chunk))
        command.upgrade(config, "head")
        command.check(config)
        asyncio.run(check(workspace, chunk))
        command.downgrade(config, prior)
        asyncio.run(check(workspace, chunk))
    finally:
        command.upgrade(config, "head")
    command.check(config)
    asyncio.run(check(workspace, chunk))


def test_completed_m5_run_and_report_survive_m6_round_trip(auth_env):
    from sqlalchemy import text

    config = Config("alembic.ini")
    prior = "0005_research_reports"
    run_id, report_id = uuid4(), uuid4()

    async def seed():
        async with api_client() as client:
            _, owner = await register(client)
            workspace, _ = await provision(client, owner)
            async with app.state.session_factory() as db, db.begin():
                await db.execute(
                    text(
                        "INSERT INTO research_runs (id, workspace_id, query, authorized_pairs, outcome) "
                        "VALUES (:id, :workspace, 'Historical report', '[]', 'insufficient_evidence')"
                    ),
                    {"id": run_id, "workspace": workspace},
                )
                await db.execute(
                    text(
                        "INSERT INTO reports (id, research_run_id, schema_version, structured_content) "
                        'VALUES (:id, :run, 1, \'{"title":"Historical report","sections":[],"targets":[],'
                        '"facts":[],"calculations":[],"comparison":[],"chart_series":[],"excerpts":[],"gaps":[]}\')'
                    ),
                    {"id": report_id, "run": run_id},
                )
            return owner

    async def read(owner):
        async with api_client() as client, app.state.session_factory() as db:
            row = (
                await db.execute(
                    text(
                        "SELECT status, attempts, completed_at, finished_at FROM research_runs WHERE id = :id"
                    ),
                    {"id": run_id},
                )
            ).one()
            assert (row.status, row.attempts) == ("completed", 0)
            assert row.completed_at == row.finished_at
            stored = await client.get(f"/api/v1/reports/{report_id}", headers=owner)
            assert stored.status_code == 200
            assert stored.json()["run_id"] == str(run_id)
            return stored.json()

    try:
        command.downgrade(config, prior)
        owner = asyncio.run(seed())
        command.upgrade(config, "head")
        first = asyncio.run(read(owner))
        command.downgrade(config, prior)
    finally:
        command.upgrade(config, "head")
    command.check(config)
    assert asyncio.run(read(owner)) == first
