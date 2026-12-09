import asyncio
from uuid import UUID

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_workspace_documents import api_client, create, register, upload
from test_workspace_documents import storage as memory_storage  # noqa: F401

from alembic import command

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("memory_storage")]


def test_m2_pdf_survives_m3_round_trip(auth_env, database_url, pdf_bytes):
    async def seed():
        async with api_client() as client:
            _, owner = await register(client)
            path = await create(client, owner)
            pdf = await upload(client, path, owner, pdf_bytes)
            assert pdf.status_code == 201
            return path, owner, pdf.json()

    path, owner, pdf = asyncio.run(seed())
    config = Config("alembic.ini")

    async def check_m2():
        engine = create_async_engine(database_url)
        try:
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text("SELECT status, size_bytes FROM documents WHERE id = :id"),
                        {"id": UUID(pdf["id"])},
                    )
                ).one()
                assert tuple(row) == ("uploaded", len(pdf_bytes))
        finally:
            await engine.dispose()

    try:
        command.downgrade(config, "0003_workspaces_documents")
        asyncio.run(check_m2())
    finally:
        command.upgrade(config, "head")
    command.check(config)

    async def after_upgrade():
        async with api_client() as client:
            response = await client.get(f"{path}/documents", headers=owner)
            assert response.json() == {
                "items": [
                    {
                        **pdf,
                        "ingestion_status": "not_requested",
                        "deletion_started_at": None,
                    }
                ],
                "jobs": [],
            }
            assert (await client.delete(path, headers=owner)).status_code == 204

    asyncio.run(after_upgrade())
