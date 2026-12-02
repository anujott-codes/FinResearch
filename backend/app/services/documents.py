import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from starlette.datastructures import UploadFile

from app.db.models import Document, Workspace
from app.schemas.documents import (
    DocumentItem,
    DocumentResponse,
    FilingDocumentItem,
    UploadedDocumentItem,
)
from app.services.ingestion_jobs import selected_pair
from app.services.storage import StorageFactory
from app.services.workspaces import (
    MAX_POSTGRES_OFFSET,
    WorkspaceNotFound,
    active_workspaces,
    lock_workspace,
    require_active_workspace,
)

PDF_SIZE_LIMIT = 10 * 1024 * 1024
PDF_CONTENT_TYPE = "application/pdf"
PDF_HEADER = re.compile(rb"%PDF-[0-9]+\.[0-9]+(?=[\r\n])")


class InvalidUpload(Exception):
    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class ValidatedPDF:
    filename: str
    size: int
    digest: str
    stream: BinaryIO


async def validate_pdf(upload: UploadFile) -> ValidatedPDF:
    filename = upload.filename or ""
    if (
        not filename.strip()
        or len(filename) > 255
        or not filename.lower().endswith(".pdf")
        or any(
            ch in "/\\" or unicodedata.category(ch) in {"Cc", "Cs"} for ch in filename
        )
    ):
        raise InvalidUpload(422, "Invalid PDF filename")
    if not upload.content_type or upload.content_type.lower() != PDF_CONTENT_TYPE:
        raise InvalidUpload(415, "Expected a PDF file")
    if upload.size is not None and upload.size > PDF_SIZE_LIMIT:
        raise InvalidUpload(413, "PDF exceeds 10 MiB")
    digest = hashlib.sha256()
    size = 0
    header = b""
    tail = b""
    while chunk := await upload.read(64 * 1024):
        if not size:
            header = chunk[:32]
        size += len(chunk)
        if size > PDF_SIZE_LIMIT:
            raise InvalidUpload(413, "PDF exceeds 10 MiB")
        digest.update(chunk)
        tail = (tail + chunk)[-1024:]
    if not size:
        raise InvalidUpload(422, "PDF is empty")
    if not PDF_HEADER.match(header) or b"%%EOF" not in tail:
        raise InvalidUpload(415, "Invalid PDF content")
    await upload.seek(0)
    return ValidatedPDF(filename, size, digest.hexdigest(), upload.file)


async def store_pdf(
    session: AsyncSession,
    owner_id: UUID,
    workspace_id: UUID,
    pdf: ValidatedPDF,
    storage_factory: StorageFactory,
) -> DocumentResponse:
    document_id = uuid4()
    key = f"workspaces/{workspace_id}/documents/{document_id}.pdf"
    await lock_workspace(session, owner_id, workspace_id)
    session.add(
        Document(
            id=document_id,
            workspace_id=workspace_id,
            filename=pdf.filename,
            content_type=PDF_CONTENT_TYPE,
            size_bytes=pdf.size,
            document_type="uploaded_pdf",
            storage_key=key,
            file_hash=pdf.digest,
            status="uploading",
        )
    )
    await session.commit()

    await lock_workspace(session, owner_id, workspace_id)
    document = await session.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
            Document.status == "uploading",
        )
    )
    if document is None:
        raise WorkspaceNotFound
    async with storage_factory() as storage:
        await storage.put(key, pdf.stream, pdf.size, PDF_CONTENT_TYPE)
    document.status = "uploaded"
    document.updated_at = datetime.now(UTC)
    await session.commit()
    return DocumentResponse.model_validate(document)


async def list_documents(
    session: AsyncSession, owner_id: UUID, workspace_id: UUID, limit: int, offset: int
) -> list[DocumentItem]:
    if offset > MAX_POSTGRES_OFFSET:
        await require_active_workspace(session, owner_id, workspace_id)
        return []
    # One statement distinguishes an empty page from a workspace that became inaccessible.
    page = (
        select(Document)
        .where(
            Document.workspace_id == Workspace.id,
            or_(
                and_(
                    Document.status == "uploaded",
                    Document.document_type == "uploaded_pdf",
                ),
                and_(
                    Document.status == "stored",
                    Document.document_type == "sec_10k",
                    selected_pair(
                        Document.workspace_id, Document.company_id, Document.fiscal_year
                    ),
                ),
            ),
        )
        .order_by(Document.created_at.desc(), Document.id.desc())
        .limit(limit)
        .offset(offset)
        .lateral()
    )
    document = aliased(Document, page)
    query = (
        active_workspaces(owner_id)
        .with_only_columns(document, maintain_column_froms=True)
        .outerjoin(page, true())
        .where(Workspace.id == workspace_id)
        .order_by(document.created_at.desc(), document.id.desc())
    )
    rows = (await session.scalars(query)).all()
    if not rows:
        raise WorkspaceNotFound
    return [
        (
            UploadedDocumentItem
            if row.document_type == "uploaded_pdf"
            else FilingDocumentItem
        ).model_validate(row)
        for row in rows
        if row is not None
    ]
