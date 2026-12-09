from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator

from app.schemas.research import (
    FinancialAnswer,
    NumericalMetric,
    ResearchReport,
    StrictModel,
)
from app.schemas.retrieval import (
    AnswerResponse,
    DocumentType,
    PassageSource,
    Question,
    Statement,
)
from app.schemas.workspaces import FiscalYears, Selections, Ticker

ChatRoute = Literal["financial", "document", "report"]
ChatStatus = Literal[
    "processing", "queued", "running", "completed", "clarification", "failed"
]


def reject_nul(message: str) -> str:
    if "\x00" in message:
        raise ValueError("Message cannot contain NUL")
    return message


class ChatRequest(StrictModel):
    message: Annotated[Question, AfterValidator(reject_nul)]
    client_message_id: UUID


class ChatInterpretation(StrictModel):
    route: ChatRoute | Literal["clarification"]
    companies: Selections | None = None
    years: FiscalYears | None = None
    metric: NumericalMetric | None = None
    document_type: DocumentType | None = None


class ChatContext(StrictModel):
    route: ChatRoute
    companies: list[Ticker]
    years: list[int]
    metric: NumericalMetric | None = None
    topic: str | None = None
    document_type: DocumentType | None = None
    pending: str | None = None
    source_document_id: UUID | None = None


class DocumentCitation(StrictModel):
    evidence_id: UUID
    document_id: UUID
    document_type: DocumentType
    ticker: str | None
    fiscal_year: int | None
    section: str | None
    source: PassageSource


class ChatDocumentAnswer(StrictModel):
    outcome: Literal["answered", "insufficient_evidence"]
    statements: list[Statement]
    citations: list[DocumentCitation]

    @classmethod
    def from_answer(cls, answer: AnswerResponse) -> "ChatDocumentAnswer":
        return cls(
            outcome=answer.status,
            statements=answer.statements,
            citations=[
                DocumentCitation.model_validate(passage.model_dump(exclude={"content"}))
                for passage in answer.citations
            ],
        )


class ChatAssistant(StrictModel):
    status: ChatStatus
    text: str
    kind: ChatRoute | None = None
    code: str | None = None
    run_id: UUID | None = None
    financial: FinancialAnswer | None = None
    document: ChatDocumentAnswer | None = None
    report: ResearchReport | None = None


class ChatTurnResponse(StrictModel):
    id: UUID
    client_message_id: UUID
    created_at: datetime
    message: str
    assistant: ChatAssistant


class ChatResponse(StrictModel):
    conversation_id: UUID
    turn: ChatTurnResponse


class ChatHistory(StrictModel):
    conversation_id: UUID
    turns: list[ChatTurnResponse]
    before: UUID | None = None
