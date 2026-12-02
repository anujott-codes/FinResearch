from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

JobState = Literal["queued", "processing", "succeeded", "failed"]
IngestionState = Literal["not_requested", "queued", "processing", "indexed", "failed"]


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_sec: StrictBool = True
    document_ids: Annotated[list[UUID], Field(max_length=20)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def validate_targets(self) -> Self:
        if not self.include_sec and not self.document_ids:
            raise ValueError("Select at least one ingestion target")
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("Document IDs must be unique")
        return self


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    kind: Literal["sec", "pdf"]
    ticker: str | None
    fiscal_year: int | None
    pdf_id: UUID | None
    document_id: UUID | None
    status: JobState
    attempts: int
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    next_attempt_at: datetime | None
    error_code: str | None
    missing_metrics: list[str]
    conflict_warnings: list[str]


class IngestResponse(BaseModel):
    jobs: list[JobSummary]
