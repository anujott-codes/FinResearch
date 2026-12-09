from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.ingestion import IngestionState, JobSummary


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    filename: str
    content_type: Literal["application/pdf"]
    size_bytes: int
    document_type: Literal["uploaded_pdf"]
    status: Literal["uploaded"]
    created_at: datetime


class UploadedDocumentItem(DocumentResponse):
    ingestion_status: IngestionState
    deletion_started_at: datetime | None


class FilingDocumentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    company_id: UUID
    fiscal_year: int
    document_type: Literal["sec_10k"]
    content_type: Literal["text/html"]
    size_bytes: int
    status: Literal["stored"]
    ingestion_status: IngestionState
    source_url: str
    accession_number: str
    filing_form: Literal["10-K"]
    report_date: date
    filed_date: date
    created_at: datetime


DocumentItem = Annotated[
    UploadedDocumentItem | FilingDocumentItem, Field(discriminator="document_type")
]


class DocumentJob(JobSummary):
    document_available: bool


class DocumentList(BaseModel):
    items: list[DocumentItem]
    jobs: list[DocumentJob]
