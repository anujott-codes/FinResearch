import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.research_intent import (
    comparative_plan,
    local_plan,
    plan_targets,
    prepare_report_request,
    validate_plan,
)
from app.ai.research_model import ResearchInputTooLarge, ResearchModel
from app.schemas.research import (
    FinancialValue,
    Gap,
    NarrativeClaim,
    Outcome,
    Plan,
    Target,
)
from app.schemas.retrieval import Passage, SearchRequest
from app.schemas.workspaces import FISCAL_YEARS
from app.services.cache import Cache
from app.services.calculations import calculate_metrics, fact_keys
from app.services.financial_facts import CONCEPTS
from app.services.financial_lookup import FactKey, FactResults, lookup_facts
from app.services.research_errors import (
    InvalidResearchOutput,
    ResearchRouteMismatch,
    ResearchUnavailable,
)
from app.services.research_evidence import (
    DocumentResults,
    ResearchScope,
    check_scope,
    retrieve_target,
    select_excerpts,
)
from app.services.retrieval import RetrievalClients


@dataclass(frozen=True)
class ResearchRuntime:
    scope: ResearchScope
    sessions: async_sessionmaker[AsyncSession]
    clients: RetrievalClients | None
    model: ResearchModel | None
    hosted_slots: asyncio.Semaphore
    report: bool
    progress: Callable[[str], Awaitable[None]] | None = None
    cache: Cache | None = None


class ResearchState(TypedDict, total=False):
    request: SearchRequest
    plan: Plan
    targets: list[Target]
    fact_keys: set[FactKey]
    facts: FactResults
    values: list[FinancialValue]
    financial_gaps: list[Gap]
    documents: DocumentResults
    outcome: Outcome
    narrative: list[NarrativeClaim]


async def classify(state: ResearchState, runtime: Runtime[ResearchRuntime]) -> dict:
    context = runtime.context
    request = state["request"]
    if context.progress is not None:
        await context.progress("planning")
    local = local_plan(request) or comparative_plan(request)
    if local is None:
        if context.model is None:
            raise ResearchUnavailable

        async def guard() -> None:
            async with context.sessions() as db:
                await check_scope(db, context.scope, documents=False)

        try:
            proposed = await context.model.plan(
                {
                    "question": request.query,
                    "filters": request.filters.model_dump(exclude_none=True),
                },
                guard,
            )
        except ResearchInputTooLarge:
            raise ResearchUnavailable from None
        plan = validate_plan(request, proposed)
    else:
        plan = local
    if context.report and plan.intent == "clarification":
        raise ResearchRouteMismatch(plan.clarification or "clarify_scope")
    if context.report != (plan.intent == "comparative"):
        raise ResearchRouteMismatch(
            "use_research" if not context.report else "use_query"
        )
    targets = plan_targets(plan)
    keys = {
        key
        for target in targets
        if (target.ticker, target.year) in context.scope.pairs
        for key in fact_keys(target)
        if (key.ticker, key.year) in context.scope.pairs
    }
    if len(targets) > 66 or len(keys) > 30:
        raise InvalidResearchOutput
    return {"plan": plan, "targets": targets, "fact_keys": keys}


async def fetch_facts(context: ResearchRuntime, keys: set[FactKey]) -> FactResults:
    async with context.sessions() as db:
        return await lookup_facts(
            db,
            context.scope.owner_id,
            context.scope.workspace_id,
            keys,
            context.scope.pairs,
            context.cache,
        )


def financial_results(
    context: ResearchRuntime,
    targets: list[Target],
    facts: FactResults,
) -> tuple[list[FinancialValue], list[Gap]]:
    values, gaps = [], []
    for target in targets:
        if target.metric == "document":
            continue
        if (target.ticker, target.year) not in context.scope.pairs:
            gaps.append(Gap(target_id=target.id, code="out_of_scope"))
            continue
        keys = fact_keys(target)
        inputs = []
        for key in keys:
            if key.year not in FISCAL_YEARS:
                code = "prior_period_outside_dataset"
            elif (key.ticker, key.year) not in context.scope.pairs:
                code = "out_of_scope"
            else:
                code = facts.gaps.get(key)
            if code:
                gaps.append(Gap(target_id=target.id, code=code, dependency=key.year))
                break
            inputs.append(facts.facts[key])
        else:
            if target.metric in CONCEPTS:
                fact = inputs[0]
                result = FinancialValue(
                    target_id=target.id,
                    value=fact.value,
                    unit="USD",
                    citation_ids=[fact.id],
                    period_end=fact.period_end,
                )
            else:
                result = calculate_metrics(target, (inputs[0], inputs[1]))
            if isinstance(result, Gap):
                gaps.append(result)
            else:
                values.append(result)
    return values, gaps


async def document_round(
    state: ResearchState,
    context: ResearchRuntime,
    targets: list[Target],
    *,
    follow_up: bool,
    financial_keys: set[FactKey] | None = None,
) -> tuple[FactResults | None, DocumentResults]:
    slots = asyncio.Semaphore(3)

    async def retrieve(target: Target) -> list[Passage] | Gap:
        async with slots:
            clients = context.clients if context.model is not None else None
            return await retrieve_target(
                context.sessions,
                context.scope,
                target,
                state["request"],
                state["plan"],
                clients,
                fallback=follow_up,
            )

    async def read_facts() -> FactResults:
        async with slots:
            return await fetch_facts(context, financial_keys)

    fact_task = None
    try:
        async with asyncio.TaskGroup() as group:
            if financial_keys:
                fact_task = group.create_task(read_facts())
            jobs = {
                target.id: group.create_task(retrieve(target)) for target in targets
            }
    except ExceptionGroup as errors:
        # A task group cancels siblings before surfacing their failure.
        raise errors.exceptions[0] from None
    passages, gaps = {}, []
    for target_id, job in jobs.items():
        result = job.result()
        if isinstance(result, Gap):
            gaps.append(result)
        else:
            passages[target_id] = result
    output = await select_excerpts(
        context.sessions,
        context.scope,
        state["request"],
        targets,
        passages,
        context.model,
        budget=4096 if follow_up else 8192,
    )
    output.gaps.extend(gaps)
    return fact_task.result() if fact_task else None, output


async def execute(state: ResearchState, runtime: Runtime[ResearchRuntime]) -> dict:
    if runtime.context.progress is not None:
        await runtime.context.progress("retrieving")
    docs = [target for target in state["targets"] if target.metric == "document"]
    facts, documents = await document_round(
        state,
        runtime.context,
        docs,
        follow_up=False,
        financial_keys=state["fact_keys"],
    )
    facts = facts or FactResults({}, {})
    values, gaps = financial_results(runtime.context, state["targets"], facts)
    return {
        "facts": facts,
        "values": values,
        "financial_gaps": gaps,
        "documents": documents,
    }


FOLLOW_UP = {"no_passage", "insufficient_evidence"}


def next_stage(state: ResearchState) -> str:
    return (
        "follow_up"
        if any(gap.code in FOLLOW_UP for gap in state["documents"].gaps)
        else "finish"
    )


async def follow_up(state: ResearchState, runtime: Runtime[ResearchRuntime]) -> dict:
    initial = state["documents"]
    retry_ids = {gap.target_id for gap in initial.gaps if gap.code in FOLLOW_UP}
    targets = [target for target in state["targets"] if target.id in retry_ids]
    _, retry = await document_round(state, runtime.context, targets, follow_up=True)
    return {
        "documents": DocumentResults(
            initial.excerpts + retry.excerpts,
            initial.citations | retry.citations,
            [gap for gap in initial.gaps if gap.target_id not in retry_ids]
            + retry.gaps,
        )
    }


def finish(state: ResearchState) -> dict:
    documents = state["documents"]
    gaps = state["financial_gaps"] + documents.gaps
    covered = {value.target_id for value in state["values"]} | {
        excerpt.target_id for excerpt in documents.excerpts
    }
    missing = {gap.target_id for gap in gaps}
    if (
        covered & missing
        or covered | missing != {target.id for target in state["targets"]}
        or len(gaps) != len(missing)
    ):
        raise InvalidResearchOutput
    if not covered and any(gap.code == "dependency_unavailable" for gap in gaps):
        raise ResearchUnavailable
    outcome = (
        "complete" if not gaps else ("partial" if covered else "insufficient_evidence")
    )
    return {"outcome": outcome}


def after_classify(state: ResearchState) -> str:
    return END if state["plan"].intent == "clarification" else "execute"


def build_graph():
    graph = StateGraph(ResearchState, context_schema=ResearchRuntime)
    graph.add_node("classify", classify)
    graph.add_node("execute", execute)
    graph.add_node("follow_up", follow_up)
    graph.add_node("finish", finish)
    graph.add_edge(START, "classify")
    graph.add_conditional_edges(
        "classify", after_classify, {END: END, "execute": "execute"}
    )
    graph.add_conditional_edges(
        "execute", next_stage, {"follow_up": "follow_up", "finish": "finish"}
    )
    graph.add_edge("follow_up", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


GRAPH = build_graph()


async def run_graph(request: SearchRequest, context: ResearchRuntime) -> ResearchState:
    config = {"recursion_limit": 8}
    if context.report:
        request = prepare_report_request(request, context.scope.pairs)
    with tracing_context(enabled=False):
        local = local_plan(request) or comparative_plan(request)
        if (
            local is not None and not (local.risks or local.topic)
        ) or context.model is None:
            return await GRAPH.ainvoke({"request": request}, config, context=context)
        if context.hosted_slots.locked():
            raise ResearchUnavailable
        async with context.hosted_slots:
            return await GRAPH.ainvoke({"request": request}, config, context=context)
