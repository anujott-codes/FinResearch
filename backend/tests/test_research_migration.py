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

    try:
        command.downgrade(config, prior)
        workspace, chunk = asyncio.run(seed())
        command.upgrade(config, "head")
        command.check(config)
        asyncio.run(check(workspace, chunk))
        command.downgrade(config, prior)
        asyncio.run(check(workspace, chunk))
    finally:
        command.upgrade(config, "head")
    command.check(config)
    asyncio.run(check(workspace, chunk))
