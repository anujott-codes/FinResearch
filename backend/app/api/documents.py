import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from python_multipart.multipart import parse_options_header
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.dependencies import Database, Limit, Offset, Owner, Storage
from app.schemas.documents import DocumentList, DocumentResponse
from app.services import documents
from app.services.documents import PDF_SIZE_LIMIT, InvalidUpload
from app.services.ingestion_errors import IngestionError
from app.services.storage import StorageUnavailable
from app.services.workspaces import require_active_workspace

router = APIRouter(prefix="/api/v1/workspaces", tags=["documents"])
ENVELOPE_SIZE_LIMIT = PDF_SIZE_LIMIT + 64 * 1024
WINDOWS_PATH = re.compile(rb"(?:[A-Za-z]:\\|\\\\)")
UPLOAD_SCHEMA = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


class SingleFileParser(MultiPartParser):
    def __init__(self, request: Request) -> None:
        super().__init__(
            request.headers, bounded_stream(request), max_files=1, max_fields=0
        )
        self.started = False
        self.finished = False
        self.file_bytes = 0
        self.upload: UploadFile | None = None

    def on_part_begin(self) -> None:
        if self.started:
            raise InvalidUpload(422, "Expected exactly one file part")
        self.started = True
        super().on_part_begin()

    def on_headers_finished(self) -> None:
        raw_disposition = self._current_part.content_disposition
        disposition, options = parse_options_header(raw_disposition)
        if disposition.lower() != b"form-data":
            raise InvalidUpload(400, "Malformed multipart body")
        if options.get(b"name") != b"file" or b"filename" not in options:
            raise InvalidUpload(422, "Expected a file part named file")
        # The multipart dependency strips drive-letter and UNC path prefixes.
        if WINDOWS_PATH.search(raw_disposition):
            raise InvalidUpload(422, "Invalid PDF filename")
        super().on_headers_finished()
        self.upload = self._current_part.file

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self.file_bytes += end - start
        if self.file_bytes > PDF_SIZE_LIMIT:
            raise InvalidUpload(413, "PDF exceeds 10 MiB")
        super().on_part_data(data, start, end)

    def on_end(self) -> None:
        self.finished = True


async def bounded_stream(request: Request) -> AsyncIterator[bytes]:
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > ENVELOPE_SIZE_LIMIT:
            raise InvalidUpload(413, "Multipart body is too large")
        yield chunk


@asynccontextmanager
async def pdf_part(request: Request) -> AsyncIterator[UploadFile]:
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    if media_type.lower() != b"multipart/form-data":
        raise InvalidUpload(415, "Expected multipart/form-data")
    if (length := request.headers.get("content-length")) is not None:
        if not length.isascii() or not length.isdecimal():
            raise InvalidUpload(400, "Malformed Content-Length")
        digits = length.lstrip("0") or "0"
        if (
            len(digits) > len(str(ENVELOPE_SIZE_LIMIT))
            or int(digits) > ENVELOPE_SIZE_LIMIT
        ):
            raise InvalidUpload(413, "Multipart body is too large")

    parser = SingleFileParser(request)
    try:
        try:
            form = await parser.parse()
        except MultiPartException:
            raise InvalidUpload(400, "Malformed multipart body") from None
        if not parser.finished:
            raise InvalidUpload(400, "Malformed multipart body")
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or len(form) != 1:
            raise InvalidUpload(422, "Expected exactly one file part")
        yield upload
    finally:
        # A truncated part can allocate a file without adding it to FormData.
        if parser.upload is not None:
            await parser.upload.close()


@router.post("/{workspace_id}/documents", status_code=201, openapi_extra=UPLOAD_SCHEMA)
async def upload_pdf(
    workspace_id: UUID,
    request: Request,
    owner_id: Owner,
    db: Database,
    storage: Storage,
    response: Response,
) -> DocumentResponse:
    await require_active_workspace(db, owner_id, workspace_id)
    await db.rollback()
    async with pdf_part(request) as upload:
        pdf = await documents.validate_pdf(upload)
        document = await documents.store_pdf(db, owner_id, workspace_id, pdf, storage)
    response.headers["Cache-Control"] = "no-store"
    return document


@router.get("/{workspace_id}/documents")
async def list_documents(
    workspace_id: UUID,
    owner_id: Owner,
    db: Database,
    response: Response,
    limit: Limit = 50,
    offset: Offset = 0,
) -> DocumentList:
    response.headers["Cache-Control"] = "no-store"
    return await documents.list_documents(db, owner_id, workspace_id, limit, offset)


@router.delete("/{workspace_id}/documents/{document_id}", status_code=204)
async def delete_pdf(
    workspace_id: UUID,
    document_id: UUID,
    owner_id: Owner,
    db: Database,
    storage: Storage,
) -> Response:
    try:
        await documents.delete_pdf(db, owner_id, workspace_id, document_id, storage)
    except documents.PDFNotFound:
        raise HTTPException(404, "Private PDF not found") from None
    except (IngestionError, StorageUnavailable):
        raise HTTPException(503, {"code": "pdf_cleanup_pending"}) from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
