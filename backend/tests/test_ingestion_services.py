import asyncio
import os
import socket
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import boto3
import httpx
import pytest
from m3_support import FIXTURES, MANIFEST, TestEmbedder, text_pdf
from sqlalchemy import select
from test_retrieval_api import TestAnswer
from test_workspace_documents import api_client, register, upload

from app.ai.indexing import COLLECTIONS, collection_name
from app.ai.parsing import HTML_PARSER_VERSION, PDF_PARSER_VERSION
from app.db.models import (
    Company,
    Document,
    DocumentChunk,
    FinancialFact,
    IngestionJob,
    Workspace,
)
from app.main import app
from app.services.financial_facts import preferred_facts
from app.services.ingestion_errors import IngestionError
from app.services.storage import open_storage
from app.workers.celery_app import app as celery_app
from app.workers.publishing import publish

pytestmark = [pytest.mark.postgres, pytest.mark.ingestion]


@pytest.fixture
def live_worker(auth_env, monkeypatch, tmp_path):
    names = (
        "STORAGE_BUCKET",
        "STORAGE_ENDPOINT_URL",
        "STORAGE_ACCESS_KEY_ID",
        "STORAGE_SECRET_ACCESS_KEY",
        "INGESTION_BROKER_URL",
        "INGESTION_CACHE_URL",
        "CHROMA_URL",
    )
    for name in names:
        setting = os.getenv(f"TEST_{name}")
        if not setting:
            pytest.fail(f"Set TEST_{name} for the isolated ingestion suite")
        monkeypatch.setenv(name, setting)
    monkeypatch.setattr(
        celery_app.conf, "broker_url", os.environ["INGESTION_BROKER_URL"]
    )
    if not os.environ["STORAGE_BUCKET"].endswith("-test"):
        pytest.fail("Use a dedicated bucket ending in -test")
    for name, value in {
        "INGESTION_ENABLED": "true",
        "ALLOW_HOSTED_PRIVATE_PDFS": "true",
        "GEMINI_API_KEY": "integration-fixture-only",
        "SEC_USER_AGENT": "FinResearch fixture test fixtures@example.test",
    }.items():
        monkeypatch.setenv(name, value)
    fault_file = tmp_path / "fault"
    log = tmp_path / "worker.log"
    env = {
        **os.environ,
        "M3_FAULT_FILE": str(fault_file),
        "PYTHONPATH": str(Path(__file__).parent),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    with (
        log.open("wb") as output,
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "m3_worker:celery_app",
                "worker",
                "-Q",
                "finresearch_ingestion",
                "--concurrency=1",
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
            ],
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as worker,
    ):
        try:
            yield fault_file, log
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)


async def workspace(client, owner, tickers, years):
    response = await client.post(
        "/api/v1/workspaces",
        headers=owner,
        json={
            "name": "M3 ingestion verification",
            "companies": tickers,
            "fiscal_years": years,
        },
    )
    assert response.status_code == 201, response.text
    return f"/api/v1/workspaces/{response.json()['id']}"


async def poll(client, owner, jobs, log, states=("succeeded", "failed")):
    current = []
    for _ in range(160):
        current = [
            (await client.get(f"/api/v1/jobs/{job['id']}", headers=owner)).json()
            for job in jobs
        ]
        if all(job["status"] in states for job in current):
            return current
        await asyncio.sleep(0.25)
    pytest.fail(f"Worker left jobs {current!r}\n{log.read_text()[-3000:]}")


async def collection(http, workspace_id):
    response = await http.get(f"{COLLECTIONS}/{collection_name(workspace_id)}")
    response.raise_for_status()
    return response.json()


async def verify_corpus(workspace_id, http):
    async with app.state.session_factory() as db:
        documents = (
            await db.scalars(
                select(Document).where(Document.workspace_id == workspace_id)
            )
        ).all()
        assert len(documents) == 7
        companies = {
            company.id: company.ticker for company in await db.scalars(select(Company))
        }
        records = {(row["ticker"], row["year"]): row for row in MANIFEST}
        async with open_storage() as storage:
            for doc in documents:
                stored = await storage.get(doc.storage_key, doc.size_bytes)
                assert sha256(stored).hexdigest() == doc.file_hash
                if doc.document_type == "sec_10k":
                    expected = records[companies[doc.company_id], doc.fiscal_year]
                    assert doc.accession_number == expected["accession"]
                    assert doc.file_hash == expected["fixture_sha256"]
                    assert stored == (FIXTURES / expected["fixture"]).read_bytes()
                    assert doc.source_url == expected["url"]
                else:
                    assert stored == text_pdf()
        chunks = (
            await db.scalars(
                select(DocumentChunk)
                .join(Document)
                .where(
                    Document.workspace_id == workspace_id,
                    DocumentChunk.configuration == Document.published_config,
                )
            )
        ).all()
        assert {c.document_id for c in chunks} == {doc.id for doc in documents}
        assert any(c.locator == {"page": 1} for c in chunks)
        assert any(c.locator == {"anchor": "financial-statements"} for c in chunks)
        count = 0
        for (ticker, year), row in records.items():
            facts = await db.scalars(
                select(FinancialFact)
                .join(Company)
                .where(Company.ticker == ticker, FinancialFact.fiscal_year == year)
            )
            coverage = preferred_facts(facts)
            assert not coverage.missing
            assert {metric: f.value for metric, f in coverage.preferred.items()} == row[
                "values_usd"
            ]
            assert all(
                f.provenance["company_facts_url"] for f in coverage.preferred.values()
            )
            for metric, fact in coverage.preferred.items():
                assert fact.accession_number == row.get("preferred_accessions", {}).get(
                    metric, row["accession"]
                )
            count += len(coverage.preferred)
        assert count == 30
        workspace = await db.get(Workspace, workspace_id)
        assert workspace.status == "ready"
        config = await collection(http, workspace_id)
        result = await http.post(
            f"{COLLECTIONS}/{config['id']}/get",
            json={"ids": [str(c.id) for c in chunks], "include": ["metadatas"]},
        )
        result.raise_for_status()
        assert set(result.json()["ids"]) == {str(c.id) for c in chunks}
        size = await http.get(f"{COLLECTIONS}/{config['id']}/count")
        assert size.json() == len(chunks)
        return (
            workspace.index_version,
            {c.id for c in chunks},
            {doc.id for doc in documents},
        )


def test_real_broker_worker_storage_and_chroma(live_worker, monkeypatch):
    control, log = live_worker

    async def run():
        from app.services.ingestion_jobs import Dispatch
        from app.workers.reconcile import reset_index

        async with (
            api_client() as client,
            httpx.AsyncClient(
                base_url=os.environ["CHROMA_URL"], trust_env=False
            ) as http,
        ):
            _, owner = await register(client)
            _, foreign = await register(client)
            url = await workspace(client, owner, ["AAPL", "MSFT"], [2022, 2023, 2024])
            workspace_id = UUID(url.rsplit("/", 1)[-1])
            try:
                pdf = await upload(client, url, owner, text_pdf())
                assert pdf.status_code == 201
                payload = {"document_ids": [pdf.json()["id"]]}
                control.write_text("parser-v2")
                accepted = await client.post(
                    f"{url}/ingest", headers=owner, json=payload
                )
                assert accepted.status_code == 202, accepted.text
                jobs = await poll(client, owner, accepted.json()["jobs"], log)
                assert all(job["status"] == "succeeded" for job in jobs), jobs
                filing_id = next(
                    job["document_id"] for job in jobs if job["kind"] == "sec"
                )
                assert (
                    await client.delete(f"{url}/documents/{filing_id}", headers=owner)
                ).status_code == 404
                assert (
                    await client.get(f"/api/v1/jobs/{jobs[0]['id']}", headers=foreign)
                ).status_code == 404
                before = await verify_corpus(workspace_id, http)

                await asyncio.to_thread(publish, [Dispatch(UUID(jobs[0]["id"]), 1)])
                repeated = await client.post(
                    f"{url}/ingest", headers=owner, json=payload
                )
                assert [item["id"] for item in repeated.json()["jobs"]] == [
                    item["id"] for item in jobs
                ]
                assert await verify_corpus(workspace_id, http) == before

                # A reset rebuilds the same chunk identities from the canonical text.
                await reset_index(workspace_id)
                rebuilt = await client.post(
                    f"{url}/ingest", headers=owner, json=payload
                )
                outcome = await poll(client, owner, rebuilt.json()["jobs"], log)
                assert all(job["status"] == "succeeded" for job in outcome), outcome
                after = await verify_corpus(workspace_id, http)
                assert after[0] > before[0] and after[1:] == before[1:]

                # The same operational reset reparses SEC originals after a parser upgrade.
                control.write_text("")
                await reset_index(workspace_id)
                upgraded = await client.post(
                    f"{url}/ingest", headers=owner, json=payload
                )
                outcome = await poll(client, owner, upgraded.json()["jobs"], log)
                assert all(job["status"] == "succeeded" for job in outcome), outcome
                revised = await verify_corpus(workspace_id, http)
                assert revised[0] > after[0] and revised[2] == after[2]
                async with app.state.session_factory() as db:
                    published = (
                        await db.scalars(
                            select(DocumentChunk)
                            .join(Document)
                            .where(
                                Document.workspace_id == workspace_id,
                                DocumentChunk.configuration
                                == Document.published_config,
                            )
                        )
                    ).all()
                    pdf_ids = {
                        c.id
                        for c in published
                        if c.parser_version == PDF_PARSER_VERSION
                    }
                    assert pdf_ids and revised[1] & after[1] == pdf_ids
                    assert {c.parser_version for c in published} == {
                        HTML_PARSER_VERSION,
                        PDF_PARSER_VERSION,
                    }

                scoped_out = next(job for job in jobs if job["ticker"] == "MSFT")
                response = await client.patch(
                    url, headers=owner, json={"companies": ["AAPL"]}
                )
                assert (
                    response.status_code == 200 and response.json()["status"] == "ready"
                )
                assert (
                    await client.get(f"/api/v1/jobs/{scoped_out['id']}", headers=owner)
                ).status_code == 404
                items = (await client.get(f"{url}/documents", headers=owner)).json()[
                    "items"
                ]
                assert len(items) == 4
                async with app.state.session_factory() as db:
                    assert (
                        await db.get(Workspace, workspace_id)
                    ).index_version == revised[0] + 1
                assert (
                    await client.patch(
                        url, headers=owner, json={"companies": ["AAPL", "MSFT"]}
                    )
                ).status_code == 200
                assert (
                    await client.get(f"/api/v1/jobs/{scoped_out['id']}", headers=owner)
                ).status_code == 200

                async def unavailable(_workspace_id):
                    raise IngestionError("index_unavailable", retryable=True)

                assert (
                    await client.patch(url, headers=owner, json={"companies": ["AAPL"]})
                ).status_code == 200
                with monkeypatch.context() as patch:
                    patch.setattr(
                        "app.services.workspaces.delete_workspace_index", unavailable
                    )
                    assert (await client.delete(url, headers=owner)).status_code == 503
                    assert (await client.get(url, headers=owner)).status_code == 404
                    assert await collection(http, workspace_id)
            finally:
                assert (await client.delete(url, headers=owner)).status_code == 204
            assert (
                await http.get(f"{COLLECTIONS}/{collection_name(workspace_id)}")
            ).status_code == 404
            with closing(
                boto3.client(
                    "s3",
                    endpoint_url=os.environ["STORAGE_ENDPOINT_URL"],
                    aws_access_key_id=os.environ["TEST_STORAGE_READER_ACCESS_KEY_ID"],
                    aws_secret_access_key=os.environ[
                        "TEST_STORAGE_READER_SECRET_ACCESS_KEY"
                    ],
                    region_name="us-east-1",
                )
            ) as reader:
                response = await asyncio.to_thread(
                    reader.list_objects_v2,
                    Bucket=os.environ["STORAGE_BUCKET"],
                    Prefix=f"workspaces/{workspace_id}/",
                )
            assert response["KeyCount"] == 0
            async with app.state.session_factory() as db:
                assert await db.get(Workspace, workspace_id) is None
                assert await db.scalar(select(FinancialFact.id).limit(1))

    asyncio.run(run())


def test_pdf_deletion_cleans_real_projection_and_invalidates_cached_evidence(
    live_worker, monkeypatch
):
    fault, log = live_worker

    class QueryFixture(TestEmbedder):
        query_version = "pdf-deletion-test-v1"

        def __init__(self):
            self.calls = 0

        async def embed_query(self, query):
            self.calls += 1
            return (await self.embed([query], None))[0]

    for key, value in {
        "RETRIEVAL_ENABLED": "true",
        "DOCUMENT_QA_ENABLED": "true",
        "ALLOW_HOSTED_PRIVATE_QA": "true",
        "M6_CACHE_ENABLED": "true",
        "M6_CACHE_URL": os.environ["INGESTION_CACHE_URL"],
    }.items():
        monkeypatch.setenv(key, value)

    async def run():
        async with (
            api_client() as client,
            httpx.AsyncClient(
                base_url=os.environ["CHROMA_URL"], trust_env=False
            ) as http,
        ):
            _, owner = await register(client)
            url = await workspace(client, owner, ["AAPL"], [2024])
            workspace_id = UUID(url.rsplit("/", 1)[-1])
            configured = app.state.retrieval_resources
            embedder = QueryFixture()
            monkeypatch.setattr(
                app.state,
                "retrieval_resources",
                replace(
                    configured,
                    clients=replace(configured.clients, embedder=embedder),
                    generator=TestAnswer(),
                ),
            )

            async def index_pdf(state):
                response = await upload(client, url, owner, text_pdf())
                assert response.status_code == 201
                document_id = response.json()["id"]
                started = await client.post(
                    f"{url}/ingest",
                    headers=owner,
                    json={"include_sec": False, "document_ids": [document_id]},
                )
                assert started.status_code == 202
                [job] = await poll(client, owner, started.json()["jobs"], log)
                assert job["status"] == state
                return UUID(document_id)

            try:
                pdf_id = await index_pdf("succeeded")
                fault.write_text("index-failure")
                draft_id = await index_pdf("failed")
                config = await collection(http, workspace_id)
                vectors = f"{COLLECTIONS}/{config['id']}"

                async def has_vectors(document_id):
                    response = await http.post(
                        f"{vectors}/get",
                        json={"where": {"document_id": str(document_id)}},
                    )
                    response.raise_for_status()
                    return bool(response.json()["ids"])

                assert await has_vectors(pdf_id)
                assert await has_vectors(draft_id)
                body = {
                    "query": "What does the PDF say?",
                    "filters": {"document_type": "uploaded_pdf"},
                }
                for _ in range(2):
                    response = await client.post(
                        f"{url}/query", headers=owner, json=body
                    )
                    assert response.status_code == 200, response.text
                    answer = response.json()
                    assert answer["status"] == "answered"
                    [citation] = answer["citations"]
                    assert citation["document_id"] == str(pdf_id)
                    assert citation["source"]["page"] == 1
                    assert "Private PDF fixture text" in citation["content"]
                assert embedder.calls == 1

                async def unavailable(*_args):
                    raise IngestionError("index_unavailable", retryable=True)

                target = f"{url}/documents/{pdf_id}"
                async with app.state.session_factory() as db:
                    key = (await db.get(Document, pdf_id)).storage_key
                with monkeypatch.context() as patch:
                    patch.setattr(
                        "app.services.documents.delete_document_index", unavailable
                    )
                    assert (
                        await client.delete(target, headers=owner)
                    ).status_code == 503
                assert await has_vectors(pdf_id)
                response = await client.post(f"{url}/query", headers=owner, json=body)
                assert response.status_code == 200
                assert response.json()["status"] == "insufficient_evidence"
                assert response.json()["citations"] == []
                assert response.json()["index_version"] == answer["index_version"] + 1
                evidence = f"{url}/evidence/{citation['evidence_id']}"
                assert (await client.get(evidence, headers=owner)).status_code == 404
                assert (await client.delete(target, headers=owner)).status_code == 204
                assert not await has_vectors(pdf_id)
                assert await has_vectors(draft_id)
                assert (
                    await client.delete(f"{url}/documents/{draft_id}", headers=owner)
                ).status_code == 204
                assert not await has_vectors(draft_id)

                async with app.state.session_factory() as db:
                    assert await db.get(Document, pdf_id) is None
                    assert await db.get(Document, draft_id) is None
                    assert (
                        await db.get(DocumentChunk, UUID(citation["evidence_id"]))
                        is None
                    )
                with closing(
                    boto3.client(
                        "s3",
                        endpoint_url=os.environ["STORAGE_ENDPOINT_URL"],
                        aws_access_key_id=os.environ[
                            "TEST_STORAGE_READER_ACCESS_KEY_ID"
                        ],
                        aws_secret_access_key=os.environ[
                            "TEST_STORAGE_READER_SECRET_ACCESS_KEY"
                        ],
                        region_name="us-east-1",
                    )
                ) as reader:
                    response = await asyncio.to_thread(
                        reader.list_objects_v2,
                        Bucket=os.environ["STORAGE_BUCKET"],
                        Prefix=key,
                    )
                assert response["KeyCount"] == 0
            finally:
                assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


def test_worker_loss_and_partial_index_recovery(live_worker, monkeypatch):
    fault, log = live_worker

    async def run():
        from app.workers.reconcile import reconcile

        async with api_client() as client:
            _, owner = await register(client)
            url = await workspace(client, owner, ["AAPL"], [2024])
            workspace_id = UUID(url.rsplit("/", 1)[-1])
            try:
                fault.write_text("index-failure")
                with socket.socket() as unavailable, monkeypatch.context() as patch:
                    unavailable.bind(("127.0.0.1", 0))
                    port = unavailable.getsockname()[1]
                    patch.setenv(
                        "CELERY_BROKER_WRITE_URL", f"redis://127.0.0.1:{port}/0"
                    )
                    response = await client.post(f"{url}/ingest", headers=owner)
                assert response.status_code == 202
                first = response.json()["jobs"]
                assert first[0]["error_code"] == "pending_publication"
                assert await reconcile() >= 1
                (failed,) = await poll(client, owner, first, log)
                assert failed["error_code"] == "test_index_failure"
                (document,) = (
                    await client.get(f"{url}/documents", headers=owner)
                ).json()["items"]
                assert document["ingestion_status"] == "failed"
                async with app.state.session_factory() as db:
                    workspace_row = await db.get(Workspace, workspace_id)
                    assert workspace_row.index_version == 0
                    assert workspace_row.status == "partial"

                fault.write_text("worker-loss")
                restarted = (await client.post(f"{url}/ingest", headers=owner)).json()[
                    "jobs"
                ]
                assert restarted[0]["id"] == failed["id"]
                job_id = UUID(failed["id"])
                for _ in range(160):
                    if not fault.read_text():
                        break
                    await asyncio.sleep(0.25)
                else:
                    pytest.fail(
                        f"Worker did not reach the upsert\n{log.read_text()[-3000:]}"
                    )
                async with app.state.session_factory() as db:
                    job = await db.get(IngestionJob, job_id)
                    assert job.status == "processing"
                    job.lease_until = datetime.now(UTC) - timedelta(seconds=1)
                    await db.commit()
                assert await reconcile() >= 1
                (recovered,) = await poll(client, owner, restarted, log)
                assert recovered["status"] == "succeeded", recovered
                assert recovered["attempts"] == 2
                assert (await client.get(url, headers=owner)).json()[
                    "status"
                ] == "ready"
            finally:
                assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


def test_deletion_waits_for_inflight_index_mutation(live_worker):
    fault, log = live_worker

    async def run():
        async with (
            api_client() as client,
            httpx.AsyncClient(
                base_url=os.environ["CHROMA_URL"], trust_env=False
            ) as http,
        ):
            _, owner = await register(client)
            url = await workspace(client, owner, ["MSFT"], [2022])
            workspace_id = UUID(url.rsplit("/", 1)[-1])
            fault.write_text("hold-write")
            accepted = await client.post(f"{url}/ingest", headers=owner)
            assert accepted.status_code == 202
            job = accepted.json()["jobs"][0]
            try:
                async with asyncio.timeout(15):
                    while fault.read_text() != "write-held":
                        await asyncio.sleep(0.05)
                assert await collection(http, workspace_id)
                async with asyncio.TaskGroup() as group:
                    pending = group.create_task(client.delete(url, headers=owner))
                    try:
                        await asyncio.sleep(0.15)
                        assert not pending.done()
                    finally:
                        fault.write_text("release")
                assert pending.result().status_code == 204
            except TimeoutError:
                pytest.fail(
                    f"Worker did not hold the index write\n{log.read_text()[-3000:]}"
                )
            finally:
                fault.write_text("release")
                await client.delete(url, headers=owner)
            assert (
                await client.get(f"/api/v1/jobs/{job['id']}", headers=owner)
            ).status_code == 404
            assert (
                await http.get(f"{COLLECTIONS}/{collection_name(workspace_id)}")
            ).status_code == 404

    asyncio.run(run())


def test_uncertain_put_reuses_the_reserved_object_key(live_worker):
    fault, log = live_worker

    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            url = await workspace(client, owner, ["AAPL"], [2023])
            fault.write_text("put-failure")
            accepted = await client.post(f"{url}/ingest", headers=owner)
            assert accepted.status_code == 202
            (job,) = accepted.json()["jobs"]
            job_path = f"/api/v1/jobs/{job['id']}"
            try:
                async with asyncio.timeout(12):
                    while True:
                        current = (await client.get(job_path, headers=owner)).json()
                        if (
                            current["status"] == "queued"
                            and current["error_code"] == "storage_unavailable"
                        ):
                            break
                        await asyncio.sleep(0.1)
                doc_id = UUID(current["document_id"])
                async with app.state.session_factory() as db, open_storage() as storage:
                    reserved = await db.get(Document, doc_id)
                    assert reserved.status == "uploading"
                    key = reserved.storage_key
                    content = await storage.get(key, reserved.size_bytes)
                    assert sha256(content).hexdigest() == reserved.file_hash
                assert (await client.get(f"{url}/documents", headers=owner)).json()[
                    "items"
                ] == []
                (recovered,) = await poll(client, owner, [job], log)
                assert recovered["status"] == "succeeded" and recovered["attempts"] == 2
                assert recovered["document_id"] == str(doc_id)
                async with app.state.session_factory() as db:
                    assert (await db.get(Document, doc_id)).storage_key == key
            finally:
                assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())
