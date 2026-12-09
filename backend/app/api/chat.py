import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.ai.chat_intent import Decision, interpret
from app.ai.research_intent import comparative_plan, local_plan
from app.ai.research_model import ResearchInputTooLarge
from app.api.auth import Settings
from app.api.dependencies import Database, Owner
from app.api.research import BODY_TOO_LARGE, RESEARCH_BODY_LIMIT, research_runtime
from app.schemas.chat import ChatAssistant, ChatHistory, ChatRequest, ChatResponse
from app.schemas.research import Clarification, FinancialAnswer
from app.services import chat
from app.services.document_qa import answer_question
from app.services.rate_limits import owner_limit
from app.services.research import execute_research
from app.services.research_errors import ResearchRouteMismatch, ResearchUnavailable
from app.services.research_evidence import check_scope, read_scope
from app.services.research_runs import stage_admission
from app.services.retrieval_errors import (
    CorpusChanged,
    CorpusTooLarge,
    RetrievalUnavailable,
)
from app.workers.research_publishing import dispatch

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/chat", tags=["chat"])
HistoryLimit = Annotated[int, Query(ge=1, le=50)]


async def route_turn(
    request: Request, pending: chat.PendingChat, message: str
) -> Decision:
    scope = pending.scope
    decision = interpret(message, scope.pairs, pending.history)
    if decision is not None:
        return decision
    state = request.app.state
    proposal = None
    if state.research_model is not None:
        if state.research_slots.locked():
            raise ResearchUnavailable

        async def guard() -> None:
            async with state.session_factory() as db:
                await check_scope(db, scope, documents=False)

        payload = {
            "message": message,
            "workspace_scope": sorted(scope.pairs),
            "recent_context": [
                prior.model_dump(
                    mode="json",
                    include={"route", "companies", "years", "metric", "document_type"},
                )
                for prior in pending.history
            ],
        }
        async with state.research_slots:
            try:
                proposal = await state.research_model.route_chat(payload, guard)
            except ResearchInputTooLarge:
                pass
    decision = interpret(
        message, scope.pairs, pending.history, proposal=proposal, fallback_done=True
    )
    assert decision is not None
    return decision


async def process_turn(
    request: Request,
    db: Database,
    pending: chat.PendingChat,
    body: ChatRequest,
    production: bool,
) -> None:
    scope = pending.scope
    state = request.app.state
    decision = await route_turn(request, pending, body.message)
    context = decision.context
    if decision.code is not None:
        await chat.save_answer(
            db,
            pending,
            ChatAssistant(
                status="clarification", code=decision.code, text=decision.text
            ),
            context,
        )
        return

    search = decision.request
    assert context is not None and search is not None
    if context.route == "report":
        await owner_limit(request, scope.owner_id, "report", production=production)
        if not state.operations.research_background_enabled:
            await chat.save_answer(
                db,
                pending,
                chat.failed(
                    "background_disabled",
                    "Background research is unavailable.",
                    kind="report",
                ),
                None,
            )
            return
        plan = local_plan(search) or comparative_plan(search)
        if plan is not None and plan.intent != "comparative":
            raise ResearchRouteMismatch(plan.clarification or "clarify_scope")
        turn = await chat.lock_pending(db, pending)
        if turn is None:
            await db.rollback()
            return
        await check_scope(db, scope, documents=False)
        accepted, delivery = await stage_admission(
            db,
            scope.owner_id,
            scope.workspace_id,
            search,
            None,
            request.state.request_id,
        )
        turn.research_run_id = accepted.run_id
        turn.processing_until = None
        turn.context = context.model_dump(mode="json")
        await db.commit()
        if delivery is not None:
            await dispatch(db, delivery)
        return

    if context.route == "financial":
        answer = await execute_research(search, research_runtime(state, scope))
        if isinstance(answer, Clarification):
            assistant = ChatAssistant(
                status="clarification", code=answer.code, text=answer.message
            )
            context = None
        elif isinstance(answer, FinancialAnswer):
            assistant = chat.financial_reply(answer)
        else:
            raise ResearchRouteMismatch("clarify_intent")
    else:
        await owner_limit(request, scope.owner_id, "document", production=production)
        configured = state.retrieval_resources
        if configured is None:
            raise RetrievalUnavailable
        options = configured.clients.settings
        private_allowed = (
            options.allow_hosted_private_pdfs and options.allow_hosted_private_qa
        )
        if context.document_type == "uploaded_pdf" and not private_allowed:
            await chat.save_answer(
                db,
                pending,
                chat.failed(
                    "private_qa_disabled",
                    "Q&A for uploaded PDFs is disabled in this deployment.",
                    kind="document",
                ),
                None,
            )
            return
        if context.document_type == "uploaded_pdf":
            document_id, clarification = await chat.resolve_pdf(
                db, scope.workspace_id, context, search.query
            )
            await db.rollback()
            if clarification:
                await chat.save_answer(
                    db,
                    pending,
                    ChatAssistant(
                        status="clarification",
                        code="clarify_document",
                        text=clarification,
                    ),
                    context.model_copy(update={"pending": search.query}),
                )
                return
            context.source_document_id = document_id
        await check_scope(db, scope, documents=True)
        await db.rollback()
        answer = await answer_question(
            db,
            scope.owner_id,
            scope.workspace_id,
            search,
            configured.clients,
            configured.generator,
            document_id=context.source_document_id,
        )
        assistant = chat.document_reply(answer)
        citation_types = {cite.document_type for cite in answer.citations}
        if citation_types == {"uploaded_pdf"}:
            context.document_type = "uploaded_pdf"
            document_ids = {cite.document_id for cite in answer.citations}
            if len(document_ids) == 1:
                context.source_document_id = next(iter(document_ids))
        elif citation_types == {"sec_10k"}:
            context.document_type = "sec_10k"
            cited_pairs = {
                (cite.ticker, cite.fiscal_year)
                for cite in answer.citations
                if (cite.ticker, cite.fiscal_year) in scope.pairs
            }
            context.companies = context.companies or sorted(
                {ticker for ticker, _ in cited_pairs}
            )
            context.years = context.years or sorted({year for _, year in cited_pairs})
    await chat.save_answer(db, pending, assistant, context)


async def execute_turn(
    request: Request,
    db: Database,
    pending: chat.PendingChat,
    body: ChatRequest,
    production: bool,
) -> HTTPException | None:
    try:
        async with asyncio.timeout(60):
            await process_turn(request, db, pending, body, production)
    except HTTPException as error:
        if error.status_code not in {429, 503}:
            raise
        code = error.detail["code"]
        await chat.save_answer(
            db, pending, chat.failed(code, "Research is temporarily unavailable."), None
        )
        return error
    except ResearchRouteMismatch as error:
        await chat.save_answer(
            db,
            pending,
            ChatAssistant(
                status="clarification",
                code=error.code,
                text="Specify the companies, fiscal years, and research topic you want to use.",
            ),
            None,
        )
    except (
        ResearchUnavailable,
        RetrievalUnavailable,
        CorpusChanged,
        CorpusTooLarge,
        TimeoutError,
    ) as error:
        code, message = (
            "research_unavailable",
            "Research is temporarily unavailable. Send the question again to retry.",
        )
        if isinstance(error, (CorpusChanged, CorpusTooLarge)):
            code, message = (
                "corpus_changed",
                "The workspace evidence changed or could not be read. Send the question again to retry.",
            )
        await chat.save_answer(db, pending, chat.failed(code, message), None)
    return None


@router.post(
    "",
    max_body_size=RESEARCH_BODY_LIMIT,
    responses={
        **BODY_TOO_LARGE,
        202: {"model": ChatResponse, "description": "Research in progress"},
        429: {"model": ChatResponse, "description": "Research limit reached"},
    },
)
async def post_chat(
    workspace_id: UUID,
    body: ChatRequest,
    request: Request,
    response: Response,
    owner_id: Owner,
    db: Database,
    settings: Settings,
) -> ChatResponse:
    production = settings.app_env == "production"
    rate_error = None
    try:
        scope = await read_scope(db, owner_id, workspace_id)
        existing = await chat.existing_turn(db, scope, body)
        turn_id = existing.id if existing else None
        await db.rollback()
        if turn_id is None:
            await owner_limit(request, owner_id, "query", production=production)
            turn = await chat.begin(db, owner_id, workspace_id, body)
            if isinstance(turn, chat.PendingChat):
                turn_id = turn.turn_id
                rate_error = await execute_turn(request, db, turn, body, production)
            else:
                turn_id = turn.id
        result = await chat.read_turn(db, owner_id, workspace_id, turn_id)
    except chat.ChatConflict as error:
        raise HTTPException(409, {"code": error.code}) from None
    response.headers["Cache-Control"] = "no-store"
    if rate_error is not None:
        response.status_code = rate_error.status_code
        response.headers.update(rate_error.headers or {})
    elif result.assistant.status in {"processing", "queued", "running"}:
        response.status_code = 202
    return ChatResponse(conversation_id=workspace_id, turn=result)


@router.get("")
async def get_chat(
    workspace_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
    limit: HistoryLimit = 20,
    before: UUID | None = None,
) -> ChatHistory:
    try:
        history = await chat.read_history(db, owner_id, workspace_id, limit, before)
    except chat.ChatConflict as error:
        raise HTTPException(422, {"code": error.code}) from None
    response.headers["Cache-Control"] = "no-store"
    return history
