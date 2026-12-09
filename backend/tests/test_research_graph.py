import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.ai import research_graph as graph
from app.ai.research_intent import (
    comparative_plan,
    local_plan,
    plan_targets,
    prepare_report_request,
    risk_heading,
    validate_plan,
)
from app.ai.research_model import GeminiResearchModel, ResearchInputTooLarge
from app.api import research as research_api
from app.schemas.research import (
    Excerpt,
    ExcerptSelection,
    NarrativeDraft,
    NarrativeReview,
    Plan,
    Target,
)
from app.schemas.retrieval import Passage, PassageSource, SearchRequest
from app.services.financial_lookup import FactResults
from app.services.research_errors import InvalidResearchOutput, ResearchRouteMismatch
from app.services.research_evidence import (
    DocumentResults,
    ResearchScope,
    research_narrative,
    select_excerpts,
)
from app.services.retrieval import Projection

COMPARISON = (
    "Compare Apple and Microsoft revenue growth, profitability and major business risks "
    "between FY2022 and FY2024; generate a report with evidence."
)
COMPARATIVE_PLAN = Plan(
    intent="comparative",
    companies=["AAPL", "MSFT"],
    years=[2022, 2023, 2024],
    metrics=["revenue", "revenue_yoy", "net_profit_margin", "operating_margin"],
    risks=True,
)
RISK_QUESTION = "What were Microsoft's key business risks in FY2024?"
REVENUE_EXPLANATION = "Why did Apple’s revenue decline in FY2023?"
MIXED_QUESTION = (
    "What was Apple’s revenue in FY2024, and what business risks did it report?"
)
MIXED_PLAN = Plan(
    intent="comparative",
    companies=["AAPL"],
    years=[2024],
    metrics=["revenue"],
    risks=True,
)


class SelectionModel:
    def __init__(self):
        self.sent = []
        self.wrong = False

    async def plan(self, payload, guard):
        if payload["question"] == COMPARISON:
            return COMPARATIVE_PLAN
        return Plan(intent="qualitative", companies=["MSFT"], years=[2024], risks=True)

    async def select(self, payload, guard):
        self.sent.append(payload)
        return ExcerptSelection(
            choices=[
                {
                    "target_id": row["target_id"],
                    "excerpt_ids": [100 if self.wrong else row["candidates"][0]["id"]],
                }
                for row in payload["targets"]
            ]
        )

    async def draft(self, payload, guard):
        return NarrativeDraft(claims=[])

    async def review(self, payload, guard):
        return NarrativeReview(accepted_ids=[])


FY24_PERFORMANCE = "Compare Apple and Microsoft's financial performance in FY2024."
MULTI_YEAR = (
    "Generate a comparative financial research report for Apple and Microsoft from FY2022 "
    "to FY2024, covering revenue, net income, profitability, and growth trends."
)
FY24_RISKS = "Compare the major business risks and financial performance of Apple and Microsoft in FY2024."
UNSUPPORTED_EPS = (
    "Compare Apple and Microsoft's EPS and major business risks in FY2024."
)
UNSUPPORTED_TESLA = "Compare Apple and Tesla's financial performance in FY2024."
VERIFY_SCOPE = frozenset({("AAPL", 2024), ("MSFT", 2024)})
PERFORMANCE = {
    "revenue",
    "net_income",
    "operating_income",
    "net_profit_margin",
    "operating_margin",
}


@pytest.mark.parametrize(
    ("question", "years", "metrics", "risks"),
    [
        (FY24_PERFORMANCE, [2024], PERFORMANCE, False),
        (
            MULTI_YEAR,
            [2022, 2023, 2024],
            PERFORMANCE - {"operating_income"} | {"revenue_yoy"},
            False,
        ),
        (FY24_RISKS, [2024], PERFORMANCE, True),
    ],
)
def test_acceptance_questions(question, years, metrics, risks):
    request = prepare_report_request(SearchRequest(query=question), VERIFY_SCOPE)
    plan = comparative_plan(request)
    assert plan.intent == "comparative"
    assert plan.companies == ["AAPL", "MSFT"]
    assert plan.years == years
    assert set(plan.metrics) == metrics
    assert plan.risks == risks
    with pytest.raises(InvalidResearchOutput):
        validate_plan(request, plan.model_copy(update={"metrics": []}))


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (UNSUPPORTED_EPS, [("metric", "EPS")]),
        (UNSUPPORTED_TESLA, [("company", "Tesla")]),
        (
            "Compare Apple and Straße’s financial performance in FY2024.",
            [("company", "Straße")],
        ),
        (
            "Compare financial performance of Apple and TSLA in FY2024.",
            [("company", "TSLA")],
        ),
        ("Compare Apple with Tesla in FY2024.", [("company", "Tesla")]),
        (
            "Compare the risks and earnings per share for Apple and Microsoft in FY2024.",
            [("metric", "earnings per share")],
        ),
        (
            "Compare EPS and revenue for Apple and Tesla in FY2024.",
            [("metric", "EPS"), ("company", "Tesla")],
        ),
    ],
)
def test_report_rejects_unsupported_items(question, expected):
    with pytest.raises(ResearchRouteMismatch) as caught:
        prepare_report_request(SearchRequest(query=question), VERIFY_SCOPE)
    assert caught.value.code == "unsupported_question"
    assert [
        (item["kind"], item["label"]) for item in caught.value.unsupported_items
    ] == expected


@pytest.mark.parametrize(
    "question",
    [
        "Compare the risks to revenue and EPS for Apple and Microsoft in FY2024.",
        "Compare the risks Apple and Microsoft disclosed about Tesla in FY2024.",
        "Compare Apple and Microsoft’s exposure to risks of Tesla in FY2024.",
        "Compare Apple and Microsoft's business risks in FY2024.",
        "Compare Apple and Microsoft profitability in FY2024.",
        "Compare AAPL and MSFT in FY2024 with evidence.",
    ],
)
def test_report_preflight_preserves_supported_scope(question):
    request = prepare_report_request(SearchRequest(query=question), VERIFY_SCOPE)
    assert (
        request.filters.companies is None
    )  # Explicit names are not workspace defaults.


def test_comparison_scope_ignores_a_company_mentioned_as_a_risk_subject():
    request = SearchRequest(
        query="Compare financial performance and risks for Apple in FY2024 related to Microsoft."
    )
    plan = comparative_plan(prepare_report_request(request, VERIFY_SCOPE))
    assert plan.companies == ["AAPL"]
    assert plan.risks


def test_report_preflight_clarifies_unnamed_peers():
    request = SearchRequest(
        query="Compare Apple and its peers' financial performance in FY2024."
    )
    with pytest.raises(ResearchRouteMismatch) as caught:
        prepare_report_request(request, VERIFY_SCOPE)
    assert caught.value.code == "clarify_scope"


def test_workspace_defaults_and_filing_targets():
    scoped = prepare_report_request(
        SearchRequest(
            query="Compare financial performance, business drivers and risks."
        ),
        frozenset({("AAPL", 2024), ("MSFT", 2024)}),
    )
    plan = comparative_plan(scoped)
    assert plan.years == [2024]
    assert {
        (target.ticker, target.document_topic)
        for target in plan_targets(plan)
        if target.metric == "document"
    } == {
        ("AAPL", "risk"),
        ("MSFT", "risk"),
        ("AAPL", "business"),
        ("MSFT", "business"),
    }
    assert risk_heading("ITEM 1A. RIS K FACTORS")
    assert risk_heading("Item 1A")
    assert not risk_heading("Item 1A. Risk Factors 20")
    assert not risk_heading("Item 1B. Unresolved Staff Comments")
    assert (
        comparative_plan(
            SearchRequest(query="Compare Apple and Microsoft EBITDA in FY2024.")
        ).clarification
        == "unsupported_question"
    )


def test_narrative_checks_source_ids_scope_and_review(monkeypatch):
    async def run():
        @asynccontextmanager
        async def sessions():
            yield object()

        async def guard(db, scope, *, documents):
            assert documents

        class Model:
            async def draft(self, payload, check):
                await check()
                assert {source["ticker"] for source in payload["excerpts"]} == {
                    "AAPL",
                    "MSFT",
                }
                return NarrativeDraft(
                    claims=[
                        {
                            "text": "Both companies disclose disruption risks.",
                            "excerpt_ids": [1, 2],
                        },
                        {
                            "text": "Both companies document significant losses.",
                            "excerpt_ids": [1],
                        },
                        {"text": "Apple lost market share.", "excerpt_ids": [3]},
                        {"text": "Microsoft lost 12% of sales.", "excerpt_ids": [2]},
                        {
                            "text": "Microsoft disclosed a supply disruption.",
                            "excerpt_ids": [2],
                        },
                    ]
                )

            async def review(self, payload, check):
                await check()
                assert [claim["id"] for claim in payload["claims"]] == [1, 5]
                return NarrativeReview(accepted_ids=[1])

        monkeypatch.setattr("app.services.research_evidence.check_scope", guard)
        targets = [
            Target(
                id=1, ticker="AAPL", year=2024, metric="document", document_topic="risk"
            ),
            Target(
                id=2, ticker="MSFT", year=2024, metric="document", document_topic="risk"
            ),
        ]
        excerpts = [
            Excerpt(
                target_id=target.id,
                citation_id=uuid4(),
                text="The company may face disruption.",
            )
            for target in targets
        ]
        scope = ResearchScope(uuid4(), uuid4(), frozenset(), Projection(0, None, None))
        claims = await research_narrative(
            sessions, scope, FY24_RISKS, targets, excerpts, Model(), seconds=1
        )
        assert [claim.excerpt_ids for claim in claims] == [[1, 2]]

        class SlowModel(Model):
            async def draft(self, payload, check):
                await asyncio.sleep(1)

        assert (
            await research_narrative(
                sessions,
                scope,
                FY24_RISKS,
                targets,
                excerpts,
                SlowModel(),
                seconds=0.01,
            )
            == []
        )

    asyncio.run(run())


@pytest.mark.parametrize(
    ("question", "ticker", "years", "metric"),
    [
        ("What was Apple’s revenue in FY2024?", "AAPL", [2024], "revenue"),
        ("Calculate Microsoft's FY2024 revenue growth.", "MSFT", [2024], "revenue_yoy"),
        (
            "Compute AAPL revenue CAGR from 2022 to 2024",
            "AAPL",
            [2022, 2024],
            "revenue_cagr",
        ),
    ],
)
def test_local_routing(question, ticker, years, metric):
    plan = local_plan(SearchRequest(query=question))
    assert (plan.intent, plan.companies, plan.years, plan.metrics) == (
        "financial",
        [ticker],
        years,
        [metric],
    )


def test_plan_scope_and_clarifications():
    request = SearchRequest(query=COMPARISON)
    targets = plan_targets(validate_plan(request, COMPARATIVE_PLAN))
    assert len(targets) == 30
    assert sum(target.metric == "document" for target in targets) == 6
    assert local_plan(request) is None
    assert (
        local_plan(SearchRequest(query="What was Apple revenue?")).clarification
        == "clarify_scope"
    )
    assert local_plan(
        SearchRequest(query="Calculate Microsoft revenue FY2023 and FY2024")
    ) is None or (
        local_plan(
            SearchRequest(query="Calculate Microsoft revenue FY2023 and FY2024")
        ).intent
        == "clarification"
    )
    with pytest.raises(InvalidResearchOutput):
        validate_plan(
            request, COMPARATIVE_PLAN.model_copy(update={"years": [2022, 2024]})
        )
    with pytest.raises(InvalidResearchOutput):
        validate_plan(request, COMPARATIVE_PLAN.model_copy(update={"risks": False}))


def test_metric_mention_in_explanatory_question_is_a_document_topic():
    request = SearchRequest(query=REVENUE_EXPLANATION)
    plan = Plan(
        intent="qualitative", companies=["AAPL"], years=[2023], topic="revenue decline"
    )
    assert local_plan(request) is None
    assert [target.metric for target in plan_targets(validate_plan(request, plan))] == [
        "document"
    ]
    with pytest.raises(InvalidResearchOutput):
        validate_plan(
            request,
            plan.model_copy(
                update={"intent": "financial", "topic": None, "metrics": ["revenue"]}
            ),
        )


@pytest.mark.parametrize(
    "question",
    [
        MIXED_QUESTION,
        "What were Apple’s business risks and revenue in FY2024?",
    ],
)
def test_mixed_plan_must_cover_both_outputs(question):
    request = SearchRequest(query=question)
    assert local_plan(request) is None
    assert [
        target.metric for target in plan_targets(validate_plan(request, MIXED_PLAN))
    ] == ["revenue", "document"]
    for rejected in (
        MIXED_PLAN.model_copy(update={"intent": "financial", "risks": False}),
        MIXED_PLAN.model_copy(update={"intent": "qualitative", "metrics": []}),
        MIXED_PLAN.model_copy(update={"metrics": ["revenue", "total_assets"]}),
    ):
        with pytest.raises(InvalidResearchOutput):
            validate_plan(request, rejected)
    conflicting = SearchRequest(query=MIXED_QUESTION, filters={"fiscal_years": [2023]})
    assert validate_plan(conflicting, MIXED_PLAN).clarification == "conflicting_filters"


def test_risk_to_revenue_does_not_request_a_revenue_figure():
    request = SearchRequest(query="What risks to revenue did Apple describe in FY2024?")
    plan = Plan(intent="qualitative", companies=["AAPL"], years=[2024], risks=True)
    assert [target.metric for target in plan_targets(validate_plan(request, plan))] == [
        "document"
    ]


def test_parallel_follow_up_and_coverage(monkeypatch):
    async def run():
        active = 0
        max_active = 0
        calls = []
        financial_finished = False

        async def facts(context, keys):
            nonlocal financial_finished
            await asyncio.sleep(0.01)
            financial_finished = True
            return FactResults({}, dict.fromkeys(keys, "missing_fact"))

        async def documents(
            sessions, scope, target, request, plan, clients, *, fallback
        ):
            nonlocal active, max_active
            calls.append((target.id, fallback))
            active += 1
            max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.005)
                return []
            finally:
                active -= 1

        @asynccontextmanager
        async def sessions():
            yield object()

        async def select(sessions, scope, request, targets, passages, model, *, budget):
            from app.schemas.research import Gap

            assert financial_finished
            return DocumentResults(
                [], {}, [Gap(target_id=key, code="no_passage") for key in passages]
            )

        monkeypatch.setattr(graph, "fetch_facts", facts)
        monkeypatch.setattr(graph, "retrieve_target", documents)
        monkeypatch.setattr(graph, "select_excerpts", select)
        context = graph.ResearchRuntime(
            scope=ResearchScope(
                uuid4(),
                uuid4(),
                frozenset(
                    (ticker, year)
                    for ticker in ("AAPL", "MSFT")
                    for year in (2022, 2023, 2024)
                ),
                Projection(0, None, None),
            ),
            sessions=sessions,
            clients=None,
            model=SelectionModel(),
            report=True,
            hosted_slots=asyncio.Semaphore(2),
        )
        state = await graph.run_graph(SearchRequest(query=COMPARISON), context)
        assert state["outcome"] == "insufficient_evidence"
        assert len(calls) == 12
        assert max_active == 3
        assert all(not follow_up for _, follow_up in calls[:6])
        assert all(follow_up for _, follow_up in calls[6:])

    asyncio.run(run())


def test_gemini_contract():
    received = []
    guards = []

    def mock(request):
        payload = json.loads(request.content)
        received.append(payload)
        assert "tools" not in payload
        if request.url.path.endswith(":countTokens"):
            return httpx.Response(200, json={"totalTokens": 100})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [{"text": COMPARATIVE_PLAN.model_dump_json()}]
                        },
                    }
                ]
            },
        )

    async def guard():
        guards.append(True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as http:
            model = GeminiResearchModel(http, "test-not-a-key", "gemini-3.1-flash-lite")
            assert await model.plan({"question": COMPARISON}, guard) == COMPARATIVE_PLAN

    asyncio.run(run())
    assert len(guards) == 2
    assert received[0]["generateContentRequest"]["contents"] == received[1]["contents"]
    assert received[1]["generationConfig"]["maxOutputTokens"] == 1200


def test_count_limit_prevents_generation():
    async def guard():
        pass

    def mock(request):
        assert request.url.path.endswith(":countTokens")
        return httpx.Response(200, json={"totalTokens": 8193})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as http:
            model = GeminiResearchModel(http, "test-not-a-key", "gemini-3.1-flash-lite")
            with pytest.raises(ResearchInputTooLarge):
                await model.plan({"question": COMPARISON}, guard)

    asyncio.run(run())


def test_excerpt_id_cannot_cross_targets():
    class WrongTarget:
        async def select(self, payload, guard):
            first, second = payload["targets"]
            return ExcerptSelection(
                choices=[
                    {
                        "target_id": first["target_id"],
                        "excerpt_ids": [second["candidates"][0]["id"]],
                    },
                    {"target_id": second["target_id"], "excerpt_ids": []},
                ]
            )

    async def run():
        scope = ResearchScope(
            uuid4(),
            uuid4(),
            frozenset({("AAPL", 2024), ("MSFT", 2024)}),
            Projection(1, None, None),
        )
        targets = [
            Target(id=i, ticker=ticker, year=2024, metric="document")
            for i, ticker in enumerate(("AAPL", "MSFT"), 1)
        ]
        passages = {
            target.id: [
                Passage(
                    evidence_id=uuid4(),
                    document_id=uuid4(),
                    document_type="sec_10k",
                    ticker=target.ticker,
                    fiscal_year=target.year,
                    section="Item 1A. Risk Factors",
                    content="Changes in customer demand can materially affect sales and operations.",
                    source=PassageSource(url="https://www.sec.gov/example"),
                )
            ]
            for target in targets
        }
        with pytest.raises(InvalidResearchOutput):
            await select_excerpts(
                None,
                scope,
                SearchRequest(query=COMPARISON),
                targets,
                passages,
                WrongTarget(),
                budget=8192,
            )

    asyncio.run(run())


def test_disconnect_cancels_and_awaits_research(monkeypatch):
    async def run():
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def execute(body, context):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()

        async def receive():
            await started.wait()
            return {"type": "http.disconnect"}

        async def read_scope(*args):
            return object()

        async def rollback():
            pass

        monkeypatch.setattr(research_api, "read_scope", read_scope)
        monkeypatch.setattr(research_api, "execute_research", execute)
        state = SimpleNamespace(
            retrieval_resources=None,
            session_factory=None,
            research_model=None,
            research_slots=asyncio.Semaphore(2),
        )
        request = SimpleNamespace(app=SimpleNamespace(state=state), receive=receive)
        with pytest.raises(HTTPException) as stopped:
            await research_api.run_request(
                request,
                SearchRequest(query=RISK_QUESTION),
                SimpleNamespace(rollback=rollback),
                uuid4(),
                uuid4(),
                report=False,
            )
        assert stopped.value.status_code == 499
        assert cleaned_up.is_set()

    asyncio.run(run())


def test_timeout_releases_hosted_capacity_and_cancels_fan_out(monkeypatch):
    async def run():
        active = set()
        cancelled = set()
        enough_work = asyncio.Event()

        async def documents(
            sessions, scope, target, request, plan, clients, *, fallback
        ):
            active.add(target.id)
            if len(active) == 2:
                enough_work.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.add(target.id)

        async def facts(context, keys):
            await asyncio.Event().wait()

        monkeypatch.setattr(graph, "retrieve_target", documents)
        monkeypatch.setattr(graph, "fetch_facts", facts)
        slots = asyncio.Semaphore(1)
        context = graph.ResearchRuntime(
            scope=ResearchScope(
                uuid4(),
                uuid4(),
                frozenset(
                    (ticker, year)
                    for ticker in ("AAPL", "MSFT")
                    for year in (2022, 2023, 2024)
                ),
                Projection(0, None, None),
            ),
            sessions=None,
            clients=None,
            model=SelectionModel(),
            report=True,
            hosted_slots=slots,
        )

        async def expire(timeout):
            await enough_work.wait()
            timeout.reschedule(asyncio.get_running_loop().time())

        with pytest.raises(TimeoutError):
            async with asyncio.timeout(2) as timeout:
                timer = asyncio.create_task(expire(timeout))
                await graph.run_graph(SearchRequest(query=COMPARISON), context)
        await timer
        assert not slots.locked()
        assert cancelled == active and len(cancelled) == 2

    asyncio.run(run())
