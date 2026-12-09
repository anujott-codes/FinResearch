import asyncio
import hashlib
import os
from uuid import UUID

import boto3
import httpx
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError
from sqlalchemy import select
from test_workspace_documents import api_client, create, register, upload

from app.db.models import Document, Workspace, WorkspaceCompany
from app.main import app

pytestmark = [pytest.mark.postgres, pytest.mark.minio]


def test_private_pdf_and_workspace_cleanup(auth_env, monkeypatch, pdf_bytes) -> None:
    required = (
        "BUCKET",
        "ENDPOINT_URL",
        "ACCESS_KEY_ID",
        "SECRET_ACCESS_KEY",
        "READER_ACCESS_KEY_ID",
        "READER_SECRET_ACCESS_KEY",
    )
    settings = {}
    for name in required:
        value = os.getenv(f"TEST_STORAGE_{name}")
        if not value:
            pytest.fail(f"Set TEST_STORAGE_{name} for the dedicated MinIO test")
        settings[name] = value
    bucket = settings["BUCKET"]
    if not bucket.endswith("-test"):
        pytest.fail("TEST_STORAGE_BUCKET must end in -test")
    for name in required[:4]:
        monkeypatch.setenv(f"STORAGE_{name}", settings[name])
    monkeypatch.setenv("STORAGE_REGION", "us-east-1")

    reader = boto3.client(
        "s3",
        endpoint_url=settings["ENDPOINT_URL"],
        region_name="us-east-1",
        aws_access_key_id=settings["READER_ACCESS_KEY_ID"],
        aws_secret_access_key=settings["READER_SECRET_ACCESS_KEY"],
        config=Config(
            s3={"addressing_style": "path"}, connect_timeout=3, read_timeout=10
        ),
    )

    def read(key: str) -> bytes:
        body = reader.get_object(Bucket=bucket, Key=key)["Body"]
        try:
            return body.read()
        finally:
            body.close()

    async def run() -> None:
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            url = await create(client, owner)
            workspace_id = UUID(url.rsplit("/", 1)[-1])
            removed = False
            try:
                response = await upload(client, url, owner, pdf_bytes)
                assert response.status_code == 201
                info = response.json()
                async with app.state.session_factory() as db:
                    row = await db.get(Document, UUID(info["id"]))
                    assert row.file_hash == hashlib.sha256(pdf_bytes).hexdigest()
                    key = row.storage_key
                assert await asyncio.to_thread(read, key) == pdf_bytes
                async with httpx.AsyncClient(timeout=5) as anonymous:
                    denied = await anonymous.get(
                        f"{settings['ENDPOINT_URL']}/{bucket}/{key}"
                    )
                    assert denied.status_code == 403
                assert (await client.get(f"{url}/documents", headers=owner)).json() == {
                    "items": [
                        {
                            **info,
                            "ingestion_status": "not_requested",
                            "deletion_started_at": None,
                        }
                    ],
                    "jobs": [],
                }
                assert (
                    await client.get(f"{url}/documents", headers=foreign)
                ).status_code == 404
                assert (await client.delete(url, headers=owner)).status_code == 204
                removed = True
                with pytest.raises(ClientError) as missing:
                    await asyncio.to_thread(reader.head_object, Bucket=bucket, Key=key)
                assert (
                    missing.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404
                )
                async with app.state.session_factory() as db:
                    assert await db.get(Workspace, workspace_id) is None
                    assert await db.get(Document, UUID(info["id"])) is None
                    assert (
                        await db.scalar(
                            select(WorkspaceCompany.workspace_id).where(
                                WorkspaceCompany.workspace_id == workspace_id
                            )
                        )
                        is None
                    )
            finally:
                if not removed:
                    await client.delete(url, headers=owner)

    try:
        asyncio.run(run())
    finally:
        reader.close()
