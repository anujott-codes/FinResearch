import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from test_workspace_documents import api_client, create, register, upload
from test_workspace_documents import storage as memory_storage  # noqa: F401

from app.api.dependencies import get_storage_factory
from app.api.ingestion import ingestion_settings
from app.core.config import IngestionSettings
from app.db.models import IngestionJob
from app.main import app
from app.services.ingestion_jobs import (
    Dispatch,
    LostAttempt,
    claim,
    guard,
    reconcile_job,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
def configured_ingestion(monkeypatch):
    settings = IngestionSettings(
        ingestion_enabled=True,
        gemini_api_key="fixture",
        sec_user_agent="FinResearch test fixtures@example.test",
    )
    monkeypatch.setitem(app.dependency_overrides, ingestion_settings, lambda: settings)
    return settings


def test_admission_scope_durability_and_expired_attempt(
    auth_env, configured_ingestion, monkeypatch
):
    async def run():
        async def unavailable(db, messages):
            assert messages
            async with app.state.session_factory() as observer:
                assert await observer.scalar(
                    select(func.count())
                    .select_from(IngestionJob)
                    .where(
                        IngestionJob.id.in_([message.job_id for message in messages])
                    )
                ) == len(messages)

        monkeypatch.setattr("app.api.ingestion.dispatch_jobs", unavailable)
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            url = await create(client, owner)
            assert (
                await client.post(f"{url}/ingest", headers=foreign)
            ).status_code == 404
            invalid = await client.post(
                f"{url}/ingest", headers=owner, json={"include_sec": False}
            )
            assert invalid.status_code == 422
            first, second = await asyncio.gather(
                client.post(f"{url}/ingest", headers=owner),
                client.post(f"{url}/ingest", headers=owner),
            )
            assert first.status_code == second.status_code == 202
            jobs = first.json()["jobs"]
            assert [j["id"] for j in jobs] == [j["id"] for j in second.json()["jobs"]]
            assert all(
                job["status"] == "queued" and job["error_code"] == "pending_publication"
                for job in jobs
            )
            listing = (await client.get(f"{url}/documents", headers=owner)).json()
            assert listing["items"] == []
            assert {job["id"] for job in listing["jobs"]} == {job["id"] for job in jobs}
            assert all(
                job["status"] == "queued" and not job["document_available"]
                for job in listing["jobs"]
            )
            assert (
                await client.get(f"/api/v1/jobs/{jobs[0]['id']}", headers=foreign)
            ).status_code == 404
            assert (
                await client.patch(url, headers=owner, json={"fiscal_years": [2022]})
            ).status_code == 409
            assert (
                await client.patch(
                    url, headers=owner, json={"name": "Rename during work"}
                )
            ).status_code == 200

            job_id = UUID(jobs[0]["id"])
            async with app.state.session_factory() as db:
                original = await claim(db, Dispatch(job_id, 1))
                with pytest.raises(LostAttempt):
                    await claim(db, Dispatch(job_id, 1))
                await db.rollback()
                job = await db.get(IngestionJob, job_id)
                job.lease_until = datetime.now(UTC) - timedelta(seconds=1)
                await db.commit()
                retry = await reconcile_job(db, job_id)
                assert retry == Dispatch(job_id, 1)
                second_attempt = await claim(db, retry)
                assert original.token != second_attempt.token
                with pytest.raises(LostAttempt):
                    await guard(db, original)
                await db.rollback()
            assert (await client.get(f"/api/v1/jobs/{job_id}", headers=owner)).json()[
                "attempts"
            ] == 2
            listing = (await client.get(f"{url}/documents", headers=owner)).json()
            progressing = next(
                job for job in listing["jobs"] if job["id"] == str(job_id)
            )
            assert progressing["status"] == "processing"
            assert not progressing["document_available"]
            assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


@pytest.mark.usefixtures("memory_storage")
def test_private_pdf_opt_in_and_whole_request_validation(
    auth_env, configured_ingestion, pdf_bytes, monkeypatch
):
    async def run():
        async def hold(_db, _messages):
            return None

        monkeypatch.setattr("app.api.ingestion.dispatch_jobs", hold)
        async with api_client() as client:
            _, owner = await register(client)
            url = await create(client, owner)
            added = await upload(client, url, owner, pdf_bytes)
            pdf_id = added.json()["id"]
            blocked = await client.post(
                f"{url}/ingest",
                headers=owner,
                json={"include_sec": False, "document_ids": [pdf_id]},
            )
            assert blocked.status_code == 503
            assert blocked.json()["detail"]["code"] == "private_pdf_embeddings_disabled"
            configured_ingestion.allow_hosted_private_pdfs = True
            assert (
                await client.post(
                    f"{url}/ingest",
                    headers=owner,
                    json={"document_ids": [pdf_id, str(uuid4())]},
                )
            ).status_code == 404
            async with app.state.session_factory() as db:
                workspace_id = UUID(url.rsplit("/", 1)[-1])
                assert not await db.scalar(
                    select(IngestionJob.id).where(
                        IngestionJob.workspace_id == workspace_id
                    )
                )
            accepted = await client.post(
                f"{url}/ingest",
                headers=owner,
                json={"include_sec": False, "document_ids": [pdf_id]},
            )
            assert accepted.status_code == 202
            assert accepted.json()["jobs"][0]["kind"] == "pdf"
            assert (await client.get(f"{url}/documents", headers=owner)).json()[
                "items"
            ][0]["ingestion_status"] == "queued"
            assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


def test_delete_processing_pdf_recovers_after_storage_failure(
    auth_env,
    configured_ingestion,
    pdf_bytes,
    memory_storage,  # noqa: F811
    monkeypatch,
):
    from app.db.models import Document
    from app.workers import reconcile

    async def run():
        async def hold(_db, _messages):
            return None

        monkeypatch.setattr("app.api.ingestion.dispatch_jobs", hold)
        monkeypatch.setattr(
            reconcile, "open_storage", app.dependency_overrides[get_storage_factory]()
        )
        configured_ingestion.allow_hosted_private_pdfs = True
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            url = await create(client, owner)
            pdf = (await upload(client, url, owner, pdf_bytes)).json()
            document_id = UUID(pdf["id"])
            target = f"{url}/documents/{document_id}"
            accepted = await client.post(
                f"{url}/ingest",
                headers=owner,
                json={"include_sec": False, "document_ids": [pdf["id"]]},
            )
            assert accepted.status_code == 202
            delivery = Dispatch(UUID(accepted.json()["jobs"][0]["id"]), 1)
            async with app.state.session_factory() as db:
                attempt = await claim(db, delivery)
            active = (await client.get(f"{url}/documents", headers=owner)).json()
            assert active["items"][0]["ingestion_status"] == "processing"
            assert active["jobs"][0]["status"] == "processing"
            assert (await client.delete(target, headers=foreign)).status_code == 404
            assert (await client.delete(target)).status_code == 401

            memory_storage.fail_delete_after = 0
            response = await client.delete(target, headers=owner)
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "pdf_cleanup_pending"
            listing = (await client.get(f"{url}/documents", headers=owner)).json()
            assert listing["items"][0]["deletion_started_at"]
            assert listing["jobs"] == []
            assert len(memory_storage.objects) == 1
            async with app.state.session_factory() as db:
                with pytest.raises(LostAttempt):
                    await guard(db, attempt)
                await db.rollback()
                with pytest.raises(LostAttempt):
                    await claim(db, delivery)
            assert (
                await client.post(
                    f"{url}/ingest",
                    headers=owner,
                    json={"include_sec": False, "document_ids": [pdf["id"]]},
                )
            ).status_code == 404

            memory_storage.fail_delete_after = None
            assert await reconcile.reconcile_pdf_deletions() == (1, 0)
            assert not memory_storage.objects
            async with app.state.session_factory() as db:
                assert await db.get(Document, document_id) is None
                assert await db.get(IngestionJob, delivery.job_id) is None
            assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())
