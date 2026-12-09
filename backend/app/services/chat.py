import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chat_intent import FILE_REFERENCE, PDF_NAME
from app.db.models import ChatTurn, Conversation, Document, ResearchRun
from app.schemas.chat import (
    ChatAssistant,
    ChatContext,
    ChatDocumentAnswer,
    ChatHistory,
    ChatRequest,
    ChatTurnResponse,
)
from app.schemas.research import FinancialAnswer
from app.schemas.retrieval import AnswerResponse
from app.services.ingestion_jobs import published_document
from app.services.reports import read_saved
from app.services.research_errors import ResearchNotFound
from app.services.research_evidence import ResearchScope, read_scope
from app.services.research_runs import clock
from app.services.retrieval import visible_evidence_ids
from app.services.workspaces import lock_workspace

HISTORY_TURNS = 6
PROCESSING_LEASE = timedelta(seconds=75)


class ChatConflict(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


@dataclass(frozen=True)
class PendingChat:
    turn_id: UUID
    scope: ResearchScope
    history: list[ChatContext]


def failed(code: str, text: str, **kwargs) -> ChatAssistant:
    return ChatAssistant(status="failed", code=code, text=text, **kwargs)


def unavailable(**kwargs) -> ChatAssistant:
    return failed(
        "source_unavailable",
        "The sources for this response are no longer available.",
        **kwargs,
    )


def interrupted() -> ChatAssistant:
    return failed(
        "chat_interrupted",
        "Processing ended before a response was saved. Send the question again to retry.",
    )


def stored_assistant(turn: ChatTurn) -> ChatAssistant | None:
    return ChatAssistant.model_validate(turn.assistant) if turn.assistant else None


def financial_reply(answer: FinancialAnswer) -> ChatAssistant:
    targets = {target.id: target for target in answer.targets}
    values = []
    for value in [*answer.facts, *answer.calculations]:
        target = targets[value.target_id]
        company = {"AAPL": "Apple", "MSFT": "Microsoft"}[target.ticker]
        metric = {
            "revenue_yoy": "revenue growth",
            "revenue_cagr": "revenue CAGR",
        }.get(target.metric, target.metric.replace("_", " "))
        period = f"FY{target.year}"
        if target.metric == "revenue_yoy":
            period = f"FY{target.year - 1} to FY{target.year}"
        elif target.start_year is not None:
            period = f"FY{target.start_year} to FY{target.year}"
        amount = f"{value.value} USD" if value.unit == "USD" else f"{value.value}%"
        values.append(f"{company} {metric} ({period}) was {amount}.")
    if not values:
        values.append(
            "The selected evidence does not contain the figures needed to answer."
        )
    return ChatAssistant(
        status="completed", kind="financial", text=" ".join(values), financial=answer
    )


def document_reply(answer: AnswerResponse) -> ChatAssistant:
    message = " ".join(statement.text for statement in answer.statements)
    return ChatAssistant(
        status="completed",
        kind="document",
        text=message
        or "The eligible workspace documents do not contain enough evidence to answer.",
        document=ChatDocumentAnswer.from_answer(answer),
    )


def eligible_context(context: ChatContext, scope: ResearchScope) -> bool:
    return all(
        (ticker, year) in scope.pairs
        for ticker in context.companies
        for year in context.years
    )


def assistant_visible(
    answer: ChatAssistant, scope: ResearchScope, evidence_ids: set[UUID]
) -> bool:
    if answer.document:
        return all(
            cite.evidence_id in evidence_ids for cite in answer.document.citations
        )
    if answer.financial:
        return all(
            (target.ticker, target.year) in scope.pairs
            and (
                target.start_year is None
                or (target.ticker, target.start_year) in scope.pairs
            )
            for target in answer.financial.targets
        ) and all(
            (cite.ticker, cite.fiscal_year) in scope.pairs
            for cite in answer.financial.citations
        )
    return True


async def evidence_for(
    db: AsyncSession, scope: ResearchScope, answers: list[ChatAssistant | None]
) -> set[UUID]:
    return await visible_evidence_ids(
        db,
        scope.owner_id,
        scope.workspace_id,
        {
            cite.evidence_id
            for answer in answers
            if answer and answer.document
            for cite in answer.document.citations
        },
    )


def turns_in(workspace_id: UUID):
    return select(ChatTurn).where(ChatTurn.workspace_id == workspace_id)


async def existing_turn(
    db: AsyncSession, scope: ResearchScope, body: ChatRequest
) -> ChatTurn | None:
    turn = await db.scalar(
        turns_in(scope.workspace_id).where(
            ChatTurn.client_message_id == body.client_message_id
        )
    )
    if turn is not None and turn.message != body.message:
        raise ChatConflict("idempotency_conflict")
    return turn


async def begin(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID, body: ChatRequest
) -> ChatTurn | PendingChat:
    await lock_workspace(db, owner_id, workspace_id)
    scope = await read_scope(db, owner_id, workspace_id)
    existing = await existing_turn(db, scope, body)
    if existing is not None:
        return existing
    now = await clock(db)
    await db.execute(
        update(ChatTurn)
        .where(ChatTurn.workspace_id == workspace_id, ChatTurn.processing_until <= now)
        .values(processing_until=None, assistant=interrupted().model_dump(mode="json"))
    )
    if await db.scalar(
        select(ChatTurn.id).where(
            ChatTurn.workspace_id == workspace_id,
            ChatTurn.processing_until.is_not(None),
        )
    ):
        raise ChatConflict("chat_in_progress")
    rows = (
        await db.scalars(
            turns_in(workspace_id)
            .order_by(ChatTurn.created_at.desc(), ChatTurn.id.desc())
            .limit(HISTORY_TURNS)
        )
    ).all()
    answers = [stored_assistant(turn) for turn in rows]
    evidence = await evidence_for(db, scope, answers)
    history = []
    for row, answer in zip(rows, answers, strict=True):
        if not row.context:
            continue
        previous = ChatContext.model_validate(row.context)
        if previous.pending and row is not rows[0]:
            continue
        if not eligible_context(previous, scope):
            continue
        if answer and (
            answer.status == "failed" or not assistant_visible(answer, scope, evidence)
        ):
            continue
        if row.research_run_id:
            run = await db.get(ResearchRun, row.research_run_id)
            if run is None or run.status == "failed":
                continue
            if run.status == "completed":
                try:
                    await read_saved(db, owner_id, run.id, by_report=False)
                except ResearchNotFound:
                    continue
        history.append(previous)
    if await db.get(Conversation, workspace_id) is None:
        db.add(Conversation(workspace_id=workspace_id))
        await db.flush()
    turn = ChatTurn(
        workspace_id=workspace_id,
        client_message_id=body.client_message_id,
        message=body.message,
        created_at=now,
        processing_until=now + PROCESSING_LEASE,
    )
    db.add(turn)
    await db.commit()
    return PendingChat(turn.id, scope, history)


async def lock_pending(db: AsyncSession, pending: PendingChat) -> ChatTurn | None:
    scope = pending.scope
    await lock_workspace(db, scope.owner_id, scope.workspace_id)
    turn = await db.scalar(
        turns_in(scope.workspace_id).where(ChatTurn.id == pending.turn_id)
    )
    if (
        turn is None
        or turn.processing_until is None
        or turn.processing_until <= await clock(db)
    ):
        return None
    return turn


async def save_answer(
    db: AsyncSession,
    pending: PendingChat,
    answer: ChatAssistant,
    context: ChatContext | None,
) -> None:
    await db.rollback()
    turn = await lock_pending(db, pending)
    if turn is None:
        await db.rollback()
        return
    scope = await read_scope(db, pending.scope.owner_id, pending.scope.workspace_id)
    evidence = await evidence_for(db, scope, [answer])
    if (
        context and not context.pending and not eligible_context(context, scope)
    ) or not assistant_visible(answer, scope, evidence):
        answer = unavailable(kind=answer.kind)
        context = None
    turn.processing_until = None
    turn.assistant = answer.model_dump(mode="json")
    turn.context = context.model_dump(mode="json") if context else None
    await db.commit()


async def linked_assistant(
    db: AsyncSession, scope: ResearchScope, run_id: UUID
) -> ChatAssistant:
    run = await db.scalar(
        select(ResearchRun).where(
            ResearchRun.id == run_id,
            ResearchRun.workspace_id == scope.workspace_id,
        )
    )
    fields = {"kind": "report", "run_id": run_id}
    if run is None:
        return unavailable(**fields)
    if run.status == "failed":
        return failed(
            run.error_code, "The research report could not be completed.", **fields
        )
    if run.status == "completed":
        try:
            report = await read_saved(db, scope.owner_id, run_id, by_report=False)
        except ResearchNotFound:
            return unavailable(**fields)
        return ChatAssistant(
            status="completed", text=report.report.title, report=report, **fields
        )
    text = (
        "The report is queued."
        if run.status == "queued"
        else "The report is in progress."
    )
    return ChatAssistant(status=run.status, text=text, **fields)


async def render_turn(
    db: AsyncSession,
    scope: ResearchScope,
    turn: ChatTurn,
    now: datetime,
    evidence: set[UUID],
    answer: ChatAssistant | None,
) -> ChatTurnResponse:
    if turn.research_run_id:
        answer = await linked_assistant(db, scope, turn.research_run_id)
    elif turn.processing_until is not None:
        answer = (
            ChatAssistant(status="processing", text="The question is being processed.")
            if turn.processing_until > now
            else interrupted()
        )
    elif answer and not assistant_visible(answer, scope, evidence):
        answer = unavailable(kind=answer.kind)
    return ChatTurnResponse(
        id=turn.id,
        client_message_id=turn.client_message_id,
        created_at=turn.created_at,
        message=turn.message,
        assistant=answer,
    )


async def read_turn(
    db: AsyncSession, owner_id: UUID, workspace_id: UUID, turn_id: UUID
) -> ChatTurnResponse:
    await lock_workspace(db, owner_id, workspace_id)
    scope = await read_scope(db, owner_id, workspace_id)
    turn = (
        await db.scalars(turns_in(workspace_id).where(ChatTurn.id == turn_id))
    ).one()
    answer = stored_assistant(turn)
    evidence = await evidence_for(db, scope, [answer])
    result = await render_turn(db, scope, turn, await clock(db), evidence, answer)
    await db.rollback()
    return result


async def read_history(
    db: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    limit: int,
    before: UUID | None,
) -> ChatHistory:
    await lock_workspace(db, owner_id, workspace_id)
    scope = await read_scope(db, owner_id, workspace_id)
    query = turns_in(workspace_id)
    if before is not None:
        cursor = await db.scalar(query.where(ChatTurn.id == before))
        if cursor is None:
            raise ChatConflict("invalid_cursor")
        query = query.where(
            tuple_(ChatTurn.created_at, ChatTurn.id) < (cursor.created_at, cursor.id)
        )
    rows = (
        await db.scalars(
            query.order_by(ChatTurn.created_at.desc(), ChatTurn.id.desc()).limit(
                limit + 1
            )
        )
    ).all()
    page = rows[:limit]
    answers = [stored_assistant(row) for row in page]
    evidence = await evidence_for(db, scope, answers)
    now = await clock(db)
    result = ChatHistory(
        conversation_id=workspace_id,
        turns=[
            await render_turn(db, scope, row, now, evidence, answer)
            for row, answer in reversed(list(zip(page, answers, strict=True)))
        ],
        before=page[-1].id if len(rows) > limit else None,
    )
    await db.rollback()
    return result


async def resolve_pdf(
    db: AsyncSession, workspace_id: UUID, context: ChatContext, question: str
) -> tuple[UUID | None, str | None]:
    query = select(Document.id, Document.filename).where(
        Document.workspace_id == workspace_id,
        Document.document_type == "uploaded_pdf",
        published_document(),
    )
    if PDF_NAME.search(question):
        # Match the filename as a whole, including when files share a suffix.
        candidates = await db.execute(
            query.where(
                func.strpos(question.casefold(), func.lower(Document.filename)) > 0
            )
        )
        matches = [
            row.id
            for row in candidates
            if re.search(
                r"(?<![\w.-])" + re.escape(row.filename) + r"(?![\w.-])",
                question,
                re.IGNORECASE,
            )
        ]
    elif context.source_document_id is not None:
        query = query.where(Document.id == context.source_document_id)
        matches = list(await db.scalars(query))
    elif FILE_REFERENCE.search(question.casefold()):
        matches = list(await db.scalars(query.limit(2)))
    else:
        return None, None
    if len(matches) > 1:
        return None, "Which uploaded PDF should I use? Include its filename."
    if not matches:
        return (
            None,
            "Which indexed PDF should I use? Include the filename of an available upload.",
        )
    return matches[0], None


async def remove_pdf_answers(
    db: AsyncSession, workspace_id: UUID, document_id: UUID
) -> None:
    await db.execute(
        update(ChatTurn)
        .where(
            ChatTurn.workspace_id == workspace_id,
            or_(
                ChatTurn.assistant.contains(
                    {"document": {"citations": [{"document_id": str(document_id)}]}}
                ),
                ChatTurn.context.contains({"source_document_id": str(document_id)}),
            ),
            ChatTurn.assistant.is_not(None),
        )
        .values(
            assistant=unavailable(kind="document").model_dump(mode="json"),
            context=None,
        )
    )
