from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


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


class DocumentList(BaseModel):
    items: list[DocumentResponse]
