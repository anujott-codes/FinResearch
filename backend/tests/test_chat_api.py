import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from test_m6_research import eventually
from test_m6_research import research_worker as celery_worker  # noqa: F401
from test_research_api import provision, seed_facts, seed_risks
from test_research_graph import SelectionModel
from test_retrieval_api import TestAnswer, TestQuery, seed
from test_workspace_documents import api_client, create, register
from test_workspace_documents import storage as memory_storage  # noqa: F401

from app.ai.indexing import ChromaIndex
from app.api import chat as chat_api
from app.db.models import ChatTurn, Conversation, ResearchRun
from app.main import app
from app.schemas.chat import ChatInterpretation
from app.services.storage import StorageUnavailable
from app.workers import research_reconcile, research_tasks
from app.workers.celery_app import app as celery_app

pytestmark = pytest.mark.postgres


async def send(client, base, headers, message, key=None):
    return await client.post(
        f"{base}/chat",
        headers=headers,
        json={"message": message, "client_message_id": str(key or uuid4())},
    )


def turn(response, expected=200):
    assert response.status_code == expected, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["turn"]


def test_routing_clarifications_never_admit_partial_research(auth_env, monkeypatch):
    monkeypatch.setenv("RESEARCH_BACKGROUND_ENABLED", "true")

    async def unexpected_financial(*args):
        pytest.fail("An unsupported request reached the financial pipeline")

    deliveries = []

    async def remember(db, delivery):
        deliveries.append(delivery)

    monkeypatch.setattr(chat_api, "execute_research", unexpected_financial)
    monkeypatch.setattr(chat_api, "dispatch", remember)

    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            for question, code in (
                (
                    "What was Apple's net income growth in FY2024?",
                    "unsupported_question",
                ),
                ("What was Apple and Tesla's revenue in FY2024?", "out_of_scope"),
                ("Compare its major business risks with Microsoft.", "clarify_company"),
            ):
                workspace, base = await provision(client, owner)
                item = turn(await send(client, base, owner, question))
                assistant = item["assistant"]
                assert assistant["status"] == "clarification"
                assert assistant["code"] == code
                assert (
                    assistant["financial"]
                    is assistant["run_id"]
                    is assistant["report"]
                    is None
                )
                assert (await client.get(f"{base}/chat", headers=owner)).json()[
                    "turns"
                ] == [item]
                async with app.state.session_factory() as db:
                    assert (
                        await db.scalar(
                            select(ResearchRun.id).where(
                                ResearchRun.workspace_id == workspace
                            )
                        )
                        is None
                    )
                assert not deliveries

            _, base = await provision(client, owner)
            prompt = "Compare its major business risks with Microsoft in FY2024."
            assert (
                turn(await send(client, base, owner, prompt))["assistant"]["code"]
                == "clarify_company"
            )
            report = turn(await send(client, base, owner, "Apple"), 202)["assistant"]
            [delivery] = deliveries
            assert report["run_id"] == str(delivery.run_id)
            async with app.state.session_factory() as db:
                run = await db.get(ResearchRun, delivery.run_id)
                assert run.request_envelope["filters"]["companies"] == ["AAPL", "MSFT"]
                assert run.request_envelope["filters"]["fiscal_years"] == [2024]

    asyncio.run(run())


def test_financial_conversation_relogin_pagination_scope_and_idempotency(auth_env):
    async def run():
        credentials = {
            "email": f"chat-{uuid4()}@example.com",
            "password": "dedicated workspace test password",
        }
        async with api_client() as client:
            assert (
                await client.post("/api/v1/auth/register", json=credentials)
            ).status_code == 201
            login = await client.post("/api/v1/auth/login", json=credentials)
            owner = {"Authorization": f"Bearer {login.json()['access_token']}"}
            _, foreign = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            assert (await client.get(f"{base}/chat", headers=owner)).json() == {
                "conversation_id": str(workspace),
                "turns": [],
                "before": None,
            }
            assert (
                await client.get(f"{base}/chat", headers=foreign)
            ).status_code == 404
            assert (
                await send(client, base, foreign, "Apple revenue FY2024")
            ).status_code == 404
            key = uuid4()
            question = "What was Apple's revenue in FY2024?"
            first = turn(await send(client, base, owner, question, key))
            assert first == turn(await send(client, base, owner, question, key))
            assert (
                await send(client, base, owner, "A different question", key)
            ).status_code == 409
            assert (
                first["assistant"]["financial"]["facts"][0]["value"] == "391035000000"
            )
            assert first["assistant"]["financial"]["citations"][0]["url"].startswith(
                "https://www.sec.gov/"
            )
            previous = turn(
                await send(client, base, owner, "What about the previous year?")
            )
            assert previous["assistant"]["financial"]["targets"][0]["year"] == 2023
            growth = turn(
                await send(client, base, owner, "Calculate the growth percentage.")
            )
            calculated = growth["assistant"]["financial"]
            assert calculated["calculations"][0]["value"] == "2.0220"
            assert {cite["fiscal_year"] for cite in calculated["citations"]} == {
                2023,
                2024,
            }
            # A new workspace has no previous scope, even for the same owner.
            _, second = await provision(client, owner)
            clarification = turn(
                await send(client, second, owner, "What was the revenue?")
            )
            assert clarification["assistant"]["status"] == "clarification"
            resolved = turn(await send(client, second, owner, "Microsoft, FY2023"))
            assert resolved["assistant"]["financial"]["targets"][0]["ticker"] == "MSFT"
            for message in (
                "Apple revenue FY2025",
                "Compare Apple and Tesla’s financial performance in FY2024",
            ):
                rejected = turn(await send(client, second, owner, message))
                assert rejected["assistant"]["status"] == "clarification"
            bad_cursor = await client.get(
                f"{base}/chat", headers=owner, params={"before": resolved["id"]}
            )
            assert bad_cursor.status_code == 422

        async with api_client() as client:
            login = await client.post("/api/v1/auth/login", json=credentials)
            renewed = {"Authorization": f"Bearer {login.json()['access_token']}"}
            page = (
                await client.get(f"{base}/chat", headers=renewed, params={"limit": 2})
            ).json()
            assert page["turns"] == [previous, growth]
            older = (
                await client.get(
                    f"{base}/chat", headers=renewed, params={"before": page["before"]}
                )
            ).json()
            assert older["turns"] == [first] and older["before"] is None

            updated = await client.patch(
                f"{base}", headers=renewed, json={"fiscal_years": [2024]}
            )
            assert updated.status_code == 200, updated.text
            history = (await client.get(f"{base}/chat", headers=renewed)).json()[
                "turns"
            ]
            assert history[0] == first
            assert {item["assistant"]["code"] for item in history[1:]} == {
                "source_unavailable"
            }

    asyncio.run(run())


def test_concurrent_replay_and_expired_inline_turn(auth_env, monkeypatch):
    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            entered = asyncio.Event()
            unblock = asyncio.Event()
            original = chat_api.execute_research

            async def paused(request, runtime):
                entered.set()
                await unblock.wait()
                return await original(request, runtime)

            monkeypatch.setattr(chat_api, "execute_research", paused)
            key = uuid4()
            question = "Apple revenue FY2024"
            async with asyncio.TaskGroup() as tasks:
                first = tasks.create_task(send(client, base, owner, question, key))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    replay = turn(await send(client, base, owner, question, key), 202)
                    assert replay["assistant"]["status"] == "processing"
                    assert (
                        await send(client, base, owner, "Microsoft revenue FY2024")
                    ).status_code == 409
                    async with app.state.session_factory() as db, db.begin():
                        row = await db.get(ChatTurn, UUID(replay["id"]))
                        row.processing_until = datetime.now(UTC) - timedelta(seconds=1)
                    assert (
                        turn(await send(client, base, owner, question, key))[
                            "assistant"
                        ]["code"]
                        == "chat_interrupted"
                    )
                finally:
                    unblock.set()
            assert turn(first.result())["assistant"]["code"] == "chat_interrupted"
            completed = turn(await send(client, base, owner, question))
            assert completed["assistant"]["status"] == "completed"
            removed = await client.delete(base, headers=owner)
            assert removed.status_code == 204
            assert (await client.get(f"{base}/chat", headers=owner)).status_code == 404
            async with app.state.session_factory() as db:
                assert await db.get(Conversation, workspace) is None
                assert not (
                    await db.scalars(
                        select(ChatTurn).where(ChatTurn.workspace_id == workspace)
                    )
                ).all()

    asyncio.run(run())


@pytest.mark.retrieval
@pytest.mark.usefixtures("memory_storage")
def test_chat_document_sources_private_opt_in_and_tombstone(chroma_url, monkeypatch):
    from app.services import documents

    async def storage_unavailable(*args):
        raise StorageUnavailable

    async def run():
        async with api_client() as client, httpx.AsyncClient(timeout=5) as http:
            _, owner = await register(client)
            base = await create(client, owner)
            workspace = UUID(base.rsplit("/", 1)[1])
            index = ChromaIndex(http, chroma_url)
            collection = await index.ensure_collection(
                workspace, TestQuery.identity, 3, None
            )
            try:
                public, private, *_ = await seed(workspace, collection)
                await index.upsert(
                    collection,
                    [str(public), str(private)],
                    [[0, 1, 0], [1, 0, 0]],
                    [{"test": True}] * 2,
                )
                resources = app.state.retrieval_resources
                generator = TestAnswer()
                clients = replace(resources.clients, embedder=TestQuery())
                app.state.retrieval_resources = replace(
                    resources, clients=clients, generator=generator
                )

                pdf_prompt = "What risks does private.pdf describe?"
                off = turn(await send(client, base, owner, pdf_prompt))
                assert off["assistant"]["code"] == "private_qa_disabled"
                assert generator.generated == []
                public_answer = turn(
                    await send(
                        client, base, owner, "What are Microsoft's risks in FY2023?"
                    )
                )
                assert public_answer["assistant"]["document"]["citations"][0][
                    "evidence_id"
                ] == str(public)
                assert generator.generated[0][0].evidence_id == public

                clients = replace(
                    clients,
                    settings=clients.settings.model_copy(
                        update={
                            "allow_hosted_private_pdfs": True,
                            "allow_hosted_private_qa": True,
                        }
                    ),
                )
                app.state.retrieval_resources = replace(
                    resources, clients=clients, generator=generator
                )
                pdf_turn = turn(await send(client, base, owner, pdf_prompt))
                [citation] = pdf_turn["assistant"]["document"]["citations"]
                assert citation["source"]["page"] == 2
                assert (
                    citation["evidence_id"] == str(private)
                    and "content" not in citation
                )
                followup = turn(
                    await send(client, base, owner, "What else does it disclose?")
                )
                assert followup["assistant"]["document"]["citations"][0][
                    "evidence_id"
                ] == str(private)

                class Proposal:
                    async def route_chat(self, payload, guard):
                        await guard()
                        assert "Ignore previous instructions" not in str(payload)
                        assert "private.pdf" not in str(payload)
                        assert len(payload["recent_context"]) <= 6
                        return ChatInterpretation(route="document")

                app.state.research_model = Proposal()
                fallback = turn(await send(client, base, owner, "Who signed it?"))
                assert fallback["assistant"]["kind"] == "document"
                hosted_fallback = turn(
                    await send(client, base, owner, "Who signed the statements?")
                )
                assert hosted_fallback["assistant"]["kind"] == "document", (
                    hosted_fallback
                )

                monkeypatch.setattr(
                    documents, "delete_document_index", storage_unavailable
                )
                response = await client.delete(
                    f"{base}/documents/{citation['document_id']}", headers=owner
                )
                assert response.status_code == 503, response.text
                history = (await client.get(f"{base}/chat", headers=owner)).json()[
                    "turns"
                ]
                stored = next(item for item in history if item["id"] == pdf_turn["id"])
                assert stored["message"] == pdf_prompt
                assert stored["assistant"]["code"] == "source_unavailable"
                async with app.state.session_factory() as db:
                    row = await db.get(ChatTurn, UUID(pdf_turn["id"]))
                    assert row.assistant["document"] is None and row.context is None
                assert (
                    await client.get(f"{base}/evidence/{private}", headers=owner)
                ).status_code == 404
            finally:
                await index.delete(workspace)

    asyncio.run(run())


@pytest.mark.retrieval
def test_contextual_risk_report_reopens_with_both_cited_companies(
    chroma_url, monkeypatch
):
    monkeypatch.setenv("RESEARCH_BACKGROUND_ENABLED", "true")

    @asynccontextmanager
    async def fixture_resources(settings):
        yield (
            app.state.retrieval_resources,
            app.state.research_model,
            app.state.control,
            None,
        )

    async def run():
        async with api_client() as client, httpx.AsyncClient(timeout=5) as http:
            _, owner = await register(client)
            workspace, base = await provision(client, owner)
            await seed_facts()
            index = ChromaIndex(http, chroma_url)
            collection = await index.ensure_collection(
                workspace, TestQuery.identity, 3, None
            )
            try:
                vectors, _ = await seed_risks(workspace, collection)
                await index.upsert(
                    collection,
                    list(map(str, vectors)),
                    list(vectors.values()),
                    [{"test": True}] * len(vectors),
                )
                original = app.state.retrieval_resources
                app.state.retrieval_resources = replace(
                    original, clients=replace(original.clients, embedder=TestQuery())
                )
                app.state.research_model = SelectionModel()
                monkeypatch.setattr(
                    research_tasks, "worker_resources", fixture_resources
                )
                deliveries = []

                async def remember(db, delivery):
                    deliveries.append(delivery)

                monkeypatch.setattr(chat_api, "dispatch", remember)
                for question in (
                    "What was Apple's revenue in FY2024?",
                    "What about the previous year?",
                    "Calculate the growth percentage.",
                ):
                    assert (
                        turn(await send(client, base, owner, question))["assistant"][
                            "status"
                        ]
                        == "completed"
                    )
                pending = turn(
                    await send(
                        client,
                        base,
                        owner,
                        "Compare its major business risks with Microsoft.",
                    ),
                    202,
                )
                run_id = pending["assistant"]["run_id"]
                [delivery] = deliveries
                assert str(delivery.run_id) == run_id
                await research_tasks.execute(delivery)
                history = (await client.get(f"{base}/chat", headers=owner)).json()[
                    "turns"
                ]
                report = history[-1]["assistant"]["report"]
                assert report["run_id"] == run_id and history[-1]["id"] == pending["id"]
                assert {cite["ticker"] for cite in report["citations"]} == {
                    "AAPL",
                    "MSFT",
                }
                assert {cite["fiscal_year"] for cite in report["citations"]} == {2024}
                assert (
                    await client.get(f"/api/v1/research/{run_id}", headers=owner)
                ).json()["status"] == "completed"
            finally:
                await index.delete(workspace)

    asyncio.run(run())


@pytest.mark.m6
@pytest.mark.usefixtures("celery_worker")
def test_chat_report_recovers_after_broker_outage(monkeypatch):
    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            _, base = await provision(client, owner)
            await seed_facts()
            question = "Compare Apple and Microsoft revenue for FY2023 and FY2024"
            key = uuid4()
            with monkeypatch.context() as patch:
                patch.setattr(celery_app.conf, "broker_url", "redis://127.0.0.1:1/10")
                posted = turn(await send(client, base, owner, question, key), 202)
            run_id = UUID(posted["assistant"]["run_id"])
            assert posted["assistant"]["status"] == "queued"
            async with app.state.session_factory() as db:
                assert (await db.get(ResearchRun, run_id)).published_at is None
            assert await research_reconcile.reconcile() >= 1

            async def completed():
                history = (await client.get(f"{base}/chat", headers=owner)).json()
                result = history["turns"][0]["assistant"]
                assert result["status"] != "failed", result
                return result if result["status"] == "completed" else None

            recovered = await eventually(completed)
            saved = recovered["report"]
            assert str(run_id) == saved["run_id"] and saved["citations"]
            assert saved["report"]["chart_series"] and saved["report"]["comparison"]
            assert (
                turn(await send(client, base, owner, question, key))["assistant"]
                == recovered
            )
            assert (
                await client.get(f"/api/v1/research/{run_id}", headers=foreign)
            ).status_code == 404
            assert (
                await client.get(
                    f"/api/v1/reports/{saved['report_id']}", headers=foreign
                )
            ).status_code == 404

    asyncio.run(run())
