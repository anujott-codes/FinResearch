import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

import httpx
import pytest
from m3_support import MANIFEST
from sqlalchemy import delete, func, select
from sqlalchemy.exc import OperationalError
from test_financial_facts import source_inputs
from test_research_graph import (
    COMPARISON,
    FY24_PERFORMANCE,
    FY24_RISKS,
    MIXED_PLAN,
    MIXED_QUESTION,
    MULTI_YEAR,
    RISK_QUESTION,
    UNSUPPORTED_EPS,
    UNSUPPORTED_TESLA,
    SelectionModel,
)
from test_retrieval_api import (
    TestQuery,
)
from test_workspace_documents import api_client, register

from app.ai import research_graph
from app.ai.indexing import ChromaIndex
from app.db.models import (
    Company,
    Document,
    DocumentChunk,
    FinancialFact,
    Report,
    ResearchRun,
    Workspace,
)
from app.main import app
from app.schemas.retrieval import SearchRequest
from app.services import research_runs
from app.services.financial_facts import normalize, persist_facts
from app.workers import research_tasks

pytestmark = [pytest.mark.postgres, pytest.mark.research]


async def provision(client, headers):
    response = await client.post(
        "/api/v1/workspaces",
        headers=headers,
        json={
            "name": "M5 test",
            "companies": ["MSFT", "AAPL"],
            "fiscal_years": [2022, 2023, 2024],
        },
    )
    assert response.status_code == 201
    workspace = UUID(response.json()["id"])
    return workspace, f"/api/v1/workspaces/{workspace}"


async def seed_facts():
    async with app.state.session_factory() as db, db.begin():
        for row in MANIFEST:
            ticker, year = row["ticker"], row["year"]
            company = await db.scalar(
                select(Company.id).where(Company.ticker == ticker)
            )
            filings, concepts = source_inputs(ticker, row["cik"])
            await persist_facts(
                db, company, year, normalize(company, ticker, year, concepts, filings)
            )


async def seed_risks(workspace, collection):
    vectors = {}
    false_hits = set()
    async with app.state.session_factory() as db, db.begin():
        row = await db.get(Workspace, workspace)
        row.vector_config = TestQuery.identity
        row.vector_collection_id = collection
        row.index_version = 1
        for filing in MANIFEST:
            ticker, fiscal_year = filing["ticker"], filing["year"]
            fields = {
                "workspace_id": workspace,
                "size_bytes": 100,
                "file_hash": "1" * 64,
                "published_config": "published",
                "ingestion_status": "indexed",
            }
            company = await db.scalar(
                select(Company.id).where(Company.ticker == ticker)
            )
            date_fields = {
                key: date.fromisoformat(filing[source])
                for key, source in (
                    ("report_date", "period_end"),
                    ("filed_date", "filed"),
                )
            }
            doc = Document(
                **fields,
                document_type="sec_10k",
                company_id=company,
                fiscal_year=fiscal_year,
                accession_number=filing["accession"],
                filing_form="10-K",
                **date_fields,
                source_url=filing["url"],
                content_type="text/html",
                status="stored",
                storage_key=f"workspaces/{workspace}/{uuid4()}",
            )
            pdf = Document(
                **fields,
                document_type="uploaded_pdf",
                filename="private.pdf",
                content_type="application/pdf",
                status="uploaded",
                storage_key=f"workspaces/{workspace}/{uuid4()}",
            )
            db.add_all([doc, pdf])
            await db.flush()
            for position, (document, heading, content) in enumerate(
                (
                    (
                        doc,
                        "ITEM 1A. RIS K FACTORS",
                        "Cybersecurity threats could interrupt our business and expose customer data.",
                    ),
                    (
                        doc,
                        "Item 1A. Risk Factors",
                        "Table of contents Item 1A Risk Factors ........ 18",
                    ),
                    (
                        doc,
                        "Item 1. Business",
                        "Unrelated information ranks higher in the vector index on purpose.",
                    ),
                    (
                        pdf,
                        "Item 1A. Risk Factors",
                        "This private text should never reach hosted research selection.",
                    ),
                )
            ):
                ident = uuid4()
                db.add(
                    DocumentChunk(
                        id=ident,
                        document_id=document.id,
                        position=position,
                        content=content,
                        section=heading,
                        locator={"anchor": "risk-factors"}
                        if document is doc
                        else {"page": 1},
                        content_hash=sha256(content.encode()).hexdigest(),
                        configuration="published",
                        parser_version="fixture",
                        chunker_version="fixture",
                    )
                )
                vectors[ident] = [0, 1, 0] if position == 0 else [1, 0, 0]
                if position:
                    false_hits.add(ident)
    return vectors, false_hits


def test_postgres_only_m5_financials(auth_env, monkeypatch):
    monkeypatch.setenv("RESEARCH_HOSTED_ENABLED", "false")
    monkeypatch.setenv("RETRIEVAL_ENABLED", "false")
    monkeypatch.setenv("DOCUMENT_QA_ENABLED", "false")
    monkeypatch.setenv("CHROMA_URL", "http://127.0.0.1:1")

    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            _, other = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            query = f"{base}/query"
            for row in MANIFEST:
                for metric, value in row["values_usd"].items():
                    result = await client.post(
                        query,
                        headers=owner,
                        json={
                            "workflow": "research",
                            "query": f"What was {row['ticker']} {metric.replace('_', ' ')} in FY{row['year']}?",
                        },
                    )
                    assert result.status_code == 200, result.text
                    assert result.headers["cache-control"] == "no-store"
                    body = result.json()
                    assert body["facts"][0]["value"] == str(value)
                    assert body["citations"][0]["accession"] == row.get(
                        "preferred_accessions", {}
                    ).get(metric, row["accession"])
            growth = {
                "workflow": "research",
                "query": "Calculate Microsoft's FY2024 revenue growth.",
            }
            assert (
                await client.post(query, headers=other, json=growth)
            ).status_code == 404
            assert (await client.post(query, json=growth)).status_code == 401
            response = await client.post(query, headers=owner, json=growth)
            assert response.json()["calculations"][0]["value"] == "15.6700"
            assert len(response.json()["calculations"][0]["citation_ids"]) == 2
            fetch_facts = research_graph.fetch_facts

            async def narrow_after_lookup(context, keys):
                facts = await fetch_facts(context, keys)
                edited = await client.patch(
                    base, headers=owner, json={"fiscal_years": [2024]}
                )
                assert edited.status_code == 200
                return facts

            with monkeypatch.context() as patch:
                patch.setattr(research_graph, "fetch_facts", narrow_after_lookup)
                stale = await client.post(query, headers=owner, json=growth)
                assert stale.status_code == 409
            async with app.state.session_factory() as db:
                assert (await db.get(Workspace, workspace)).index_version == 0
            missing = (await client.post(query, headers=owner, json=growth)).json()
            assert missing["gaps"] == [
                {"target_id": 1, "code": "out_of_scope", "dependency": 2023}
            ]
            assert not missing["citations"]
            legacy = await client.post(query, headers=owner, json={"query": "risk"})
            assert legacy.status_code == 503
            oversized = await client.post(query, headers=owner, content=b" " * 17000)
            assert oversized.status_code == 413

    asyncio.run(run())


def test_unsupported_report_rejected_before_admission_and_after_legacy_admission(
    auth_env, monkeypatch
):
    monkeypatch.setenv("RESEARCH_BACKGROUND_ENABLED", "true")
    dispatched = []

    async def deliver(db, delivery):
        dispatched.append(delivery)

    class UnusedModel:
        async def plan(self, payload, guard):
            pytest.fail("Unsupported input must be rejected before hosted planning")

    class Control:
        async def publish(self, channel, event):
            pass

    @asynccontextmanager
    async def fixture_resources(settings):
        yield None, UnusedModel(), Control(), None

    monkeypatch.setattr("app.api.research.dispatch", deliver)
    monkeypatch.setattr(research_tasks, "worker_resources", fixture_resources)

    async def run():
        async with api_client() as client:
            owner_id, owner = await register(client)
            workspace, base = await provision(client, owner)
            for query, kind, label in (
                (UNSUPPORTED_EPS, "metric", "EPS"),
                (UNSUPPORTED_TESLA, "company", "Tesla"),
            ):
                response = await client.post(
                    f"{base}/research", headers=owner, json={"query": query}
                )
                assert response.status_code == 422
                assert response.json()["detail"] == {
                    "code": "unsupported_question",
                    "unsupported_items": [{"kind": kind, "label": label}],
                }
            assert not dispatched
            history = await client.get(f"{base}/research", headers=owner)
            assert history.json()["items"] == []

            async with app.state.session_factory() as db:
                accepted, delivery = await research_runs.admit(
                    db,
                    owner_id,
                    workspace,
                    SearchRequest(query=UNSUPPORTED_EPS),
                    None,
                    uuid4(),
                )
            await research_tasks.execute(delivery)
            response = await client.get(
                f"/api/v1/research/{accepted.run_id}", headers=owner
            )
            assert response.json()["status"] == "failed"
            assert response.json()["error"] == {"code": "unsupported_question"}
            history = await client.get(
                f"{base}/research", headers=owner, params={"view": "reports"}
            )
            assert history.json()["items"] == []

            response = await client.patch(
                base, headers=owner, json={"companies": ["AAPL"]}
            )
            assert response.status_code == 200
            await seed_facts()
            response = await client.post(
                f"{base}/research", headers=owner, json={"query": FY24_PERFORMANCE}
            )
            assert response.status_code == 202
            await research_tasks.execute(dispatched[-1])
            response = await client.get(
                f"/api/v1/research/{response.json()['run_id']}", headers=owner
            )
            result = response.json()
            assert result["outcome"] == "partial"
            saved = await client.get(
                f"/api/v1/reports/{result['report_id']}", headers=owner
            )
            report = saved.json()["report"]
            targets = {target["id"]: target for target in report["targets"]}
            assert len(report["gaps"]) == 5
            assert all(
                gap["code"] == "out_of_scope"
                and targets[gap["target_id"]]["ticker"] == "MSFT"
                for gap in report["gaps"]
            )

    asyncio.run(run())


@pytest.mark.retrieval
def test_public_research_report_and_saved_visibility(chroma_url, monkeypatch):
    monkeypatch.setenv("RESEARCH_BACKGROUND_ENABLED", "true")

    @asynccontextmanager
    async def fixture_resources(settings):
        yield (
            app.state.retrieval_resources,
            app.state.research_model,
            app.state.control,
            None,
        )

    async def deliver(db, delivery):
        await research_tasks.execute(delivery)

    monkeypatch.setattr(research_tasks, "worker_resources", fixture_resources)
    monkeypatch.setattr("app.api.research.dispatch", deliver)

    async def run():
        async with api_client() as client, httpx.AsyncClient(timeout=5) as http:
            _, owner = await register(client)
            _, foreign = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            index = ChromaIndex(http, chroma_url)
            collection = await index.ensure_collection(
                workspace, TestQuery.identity, 3, None
            )
            try:
                vectors, false_hits = await seed_risks(workspace, collection)
                await index.upsert(
                    collection,
                    list(map(str, vectors)),
                    list(vectors.values()),
                    [{"test": True}] * len(vectors),
                )
                original = app.state.retrieval_resources
                app.state.retrieval_resources = replace(
                    original,
                    clients=replace(original.clients, embedder=TestQuery()),
                )
                model = SelectionModel()
                app.state.research_model = model
                query = await client.post(
                    f"{base}/query",
                    headers=owner,
                    json={
                        "workflow": "research",
                        "query": RISK_QUESTION,
                    },
                )
                assert query.status_code == 200, query.text
                assert query.json()["kind"] == "qualitative"
                assert all("private" not in str(payload) for payload in model.sent)
                options = {"query": COMPARISON, "mode": "dense"}

                async def submit(payload=options):
                    response = await client.post(
                        f"{base}/research", headers=owner, json=payload
                    )
                    assert response.status_code == 202, response.text
                    assert response.json()["status"] == "queued"
                    status = await client.get(
                        response.headers["location"], headers=owner
                    )
                    assert status.status_code == 200
                    return response.headers["location"], status.json()

                run_url, body = await submit()
                assert body["status"] == "completed", body
                report_url = f"/api/v1/reports/{body['report_id']}"
                saved = await client.get(report_url, headers=owner)
                assert saved.status_code == 200, saved.text
                saved_body = saved.json()
                report = saved_body["report"]
                assert len(report["targets"]) == 30
                assert len(report["excerpts"]) == 6
                assert len(report["comparison"]) == 24
                assert [gap["code"] for gap in report["gaps"]] == [
                    "prior_period_outside_dataset"
                ] * 2
                assert not any(str(ident) in saved.text for ident in false_hits)
                growth = next(
                    cell["value"]
                    for cell in report["comparison"]
                    if (cell["value"] and cell["value"]["value"] == "15.6700")
                )
                assert len(growth["citation_ids"]) == 2
                assert (
                    await client.get(report_url, headers=foreign)
                ).status_code == 404
                assert (await client.get(run_url, headers=foreign)).status_code == 404

                model.wrong = True
                _, rejected = await submit()
                assert rejected["status"] == "failed", rejected
                assert rejected["error"] == {"code": "invalid_research_output"}
                model.wrong = False
                save = research_runs.insert_report

                async def failed_save(*args, **kwargs):
                    await save(*args, **kwargs)
                    raise OperationalError(
                        None, None, RuntimeError("sensitive database data")
                    )

                with monkeypatch.context() as patch:
                    patch.setattr(research_runs, "insert_report", failed_save)
                    _, failure = await submit()
                    assert failure["status"] == "queued"
                    assert failure["attempts"] == 1
                    assert "sensitive database data" not in str(failure)
                async with app.state.session_factory() as db:
                    assert (
                        await db.scalar(
                            select(func.count())
                            .select_from(Report)
                            .join(ResearchRun)
                            .where(ResearchRun.workspace_id == workspace)
                        )
                        == 1
                    )
                _, repeat = await submit()
                assert (
                    repeat["status"] == "completed"
                    and repeat["report_id"] != body["report_id"]
                )

                for question in (FY24_PERFORMANCE, MULTI_YEAR, FY24_RISKS):
                    _, result = await submit({"query": question})
                    assert result["status"] == "completed", result
                    saved_query = (
                        await client.get(
                            f"/api/v1/reports/{result['report_id']}", headers=owner
                        )
                    ).json()
                    content = saved_query["report"]
                    sections = {section["title"] for section in content["sections"]}
                    assert {
                        "Executive summary",
                        "Financial comparison",
                        "Growth and profitability",
                    } <= sections
                    assert ("Multi-year trends" in sections) == (question == MULTI_YEAR)
                    assert ("Business risks" in sections) == (question == FY24_RISKS)
                    assert {
                        excerpt["citation_id"] for excerpt in content["excerpts"]
                    } <= {citation["id"] for citation in saved_query["citations"]}
                    if question == MULTI_YEAR:
                        assert {target["year"] for target in content["targets"]} == {
                            2022,
                            2023,
                            2024,
                        }
                        assert any(
                            value["value"] == "15.6700"
                            for value in content["calculations"]
                        )
                    if question == FY24_RISKS:
                        assert len(content["excerpts"]) == 2
                    assert {value["value"] for value in content["facts"]} >= {
                        "391035000000",
                        "245122000000",
                        "93736000000",
                        "88136000000",
                    }
                    assert all(
                        set(finding["citation_ids"])
                        <= {citation["id"] for citation in saved_query["citations"]}
                        for finding in content["findings"]
                    )

                select_excerpts = model.select

                async def change_projection(payload, guard):
                    await guard()
                    async with app.state.session_factory() as db, db.begin():
                        row = await db.get(Workspace, workspace)
                        row.index_version += 1
                    return await select_excerpts(payload, guard)

                with monkeypatch.context() as patch:
                    patch.setattr(model, "select", change_projection)
                    _, changed = await submit()
                    assert changed["status"] == "queued" and changed["attempts"] == 1

                cited = next(c for c in saved_body["citations"] if c["kind"] == "chunk")
                cited_chunk = UUID(cited["chunk_id"])
                original_text = None

                async def alter_excerpt(payload, guard):
                    nonlocal original_text
                    await guard()
                    async with app.state.session_factory() as db, db.begin():
                        chunk = await db.get(DocumentChunk, cited_chunk)
                        original_text = chunk.content
                        chunk.content = (
                            "The source passage changed after candidate selection."
                        )
                    return await select_excerpts(payload, guard)

                try:
                    with monkeypatch.context() as patch:
                        patch.setattr(model, "select", alter_excerpt)
                        _, changed = await submit()
                        assert (
                            changed["status"] == "queued" and changed["attempts"] == 1
                        )
                finally:
                    if original_text is not None:
                        async with app.state.session_factory() as db, db.begin():
                            chunk = await db.get(DocumentChunk, cited_chunk)
                            chunk.content = original_text

                amendment = uuid4()

                async def change_fact(payload, guard):
                    await guard()
                    async with app.state.session_factory() as db, db.begin():
                        source = await db.scalar(
                            select(FinancialFact)
                            .join(Company)
                            .where(
                                Company.ticker == "MSFT",
                                FinancialFact.fiscal_year == 2024,
                                FinancialFact.metric == "revenue",
                            )
                            .order_by(FinancialFact.filed_date.desc())
                            .limit(1)
                        )
                        accession = "0000950170-24-999999"
                        db.add(
                            FinancialFact(
                                id=amendment,
                                company_id=source.company_id,
                                metric=source.metric,
                                taxonomy=source.taxonomy,
                                concept=source.concept,
                                unit=source.unit,
                                value=Decimal(246000000000),
                                period_start=source.period_start,
                                period_end=source.period_end,
                                fiscal_year=source.fiscal_year,
                                accession_number=accession,
                                form="10-K/A",
                                filed_date=source.filed_date + timedelta(days=1),
                                provenance={
                                    "filing_url": "https://www.sec.gov/Archives/edgar/data/789019/000095017024999999/amendment.htm"
                                },
                            )
                        )
                    return await select_excerpts(payload, guard)

                try:
                    with monkeypatch.context() as patch:
                        patch.setattr(model, "select", change_fact)
                        _, changed = await submit()
                        assert (
                            changed["status"] == "queued" and changed["attempts"] == 1
                        )
                    historical = await client.get(report_url, headers=owner)
                    assert historical.json() == saved_body
                finally:
                    async with app.state.session_factory() as db, db.begin():
                        await db.execute(
                            delete(FinancialFact).where(FinancialFact.id == amendment)
                        )

                patch = await client.patch(
                    base, headers=owner, json={"fiscal_years": [2022, 2023]}
                )
                assert patch.status_code == 200
                assert (await client.get(report_url, headers=owner)).status_code == 404
                patch = await client.patch(
                    base, headers=owner, json={"fiscal_years": [2022, 2023, 2024]}
                )
                assert patch.status_code == 200
                assert (await client.get(report_url, headers=owner)).status_code == 200

                async def omit_risks(payload, guard):
                    return MIXED_PLAN.model_copy(
                        update={"intent": "financial", "risks": False}
                    )

                async def keep_both_outputs(payload, guard):
                    return MIXED_PLAN

                mixed_query = {"query": MIXED_QUESTION, "workflow": "research"}
                dispatched = len(model.sent)
                with monkeypatch.context() as patch:
                    patch.setattr(model, "plan", omit_risks)
                    dropped = await client.post(
                        f"{base}/query", headers=owner, json=mixed_query
                    )
                    assert dropped.status_code == 503
                    assert len(model.sent) == dispatched
                    patch.setattr(model, "plan", keep_both_outputs)
                    redirected = await client.post(
                        f"{base}/query", headers=owner, json=mixed_query
                    )
                    assert redirected.status_code == 422
                    assert redirected.json()["detail"]["code"] == "use_research"
                    assert len(model.sent) == dispatched
                    _, mixed = await submit({"query": MIXED_QUESTION})
                    assert mixed["status"] == "completed", mixed
                    mixed_report = (
                        await client.get(
                            f"/api/v1/reports/{mixed['report_id']}", headers=owner
                        )
                    ).json()["report"]
                    assert [target["metric"] for target in mixed_report["targets"]] == [
                        "revenue",
                        "document",
                    ]
                    assert mixed_report["facts"][0]["value"] == "391035000000"
                    assert mixed_report["excerpts"]

                cited = next(c for c in saved_body["citations"] if c["kind"] == "chunk")
                async with app.state.session_factory() as db, db.begin():
                    await db.execute(
                        delete(DocumentChunk).where(
                            DocumentChunk.id == UUID(cited["chunk_id"])
                        )
                    )
                assert (await client.get(report_url, headers=owner)).status_code == 404
                assert (await client.get(run_url, headers=owner)).status_code == 404
                async with app.state.session_factory() as db, db.begin():
                    await db.execute(delete(Workspace).where(Workspace.id == workspace))
                    assert await db.get(ResearchRun, UUID(body["run_id"])) is None
                    assert (
                        await db.scalar(select(func.count()).select_from(FinancialFact))
                        >= 30
                    )
            finally:
                await index.delete(workspace)

    asyncio.run(run())
