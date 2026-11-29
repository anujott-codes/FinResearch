import asyncio
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import SpooledTemporaryFile

from app.api import documents as routes
from app.api.dependencies import get_existing_user_id, get_storage_factory
from app.db.session import get_session
from app.main import app
from app.schemas.workspaces import WorkspaceCreate, WorkspacePatch
from app.services.documents import PDF_SIZE_LIMIT, InvalidUpload, validate_pdf


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"name": None},
        {"name": "   "},
        {"name": "x" * 121},
        {"companies": []},
        {"companies": ["MSFT", " msft"]},
        {"companies": ["GOOG"]},
        {"fiscal_years": [2021]},
        {"fiscal_years": ["2024"]},
        {"fiscal_years": [True]},
        {"fiscal_years": [2023, 2023]},
        {"owner_id": "invalid"},
    ],
)
def test_patch_validation(patch: dict) -> None:
    with pytest.raises(ValidationError):
        WorkspacePatch.model_validate(patch)


def test_create_validation() -> None:
    data = WorkspaceCreate(
        name=" Demo ", companies=[" aapl ", "msft"], fiscal_years=[2023]
    )
    assert data.model_dump() == {
        "name": "Demo",
        "companies": ["AAPL", "MSFT"],
        "fiscal_years": [2023],
    }
    with pytest.raises(ValidationError):
        WorkspaceCreate.model_validate({"name": "Demo", "companies": ["AAPL"]})


@pytest.mark.parametrize("schema", [WorkspaceCreate, WorkspacePatch])
def test_workspace_name_rejects_nul(schema) -> None:
    with pytest.raises(ValidationError) as error:
        schema.model_validate(
            {"name": "bad\x00name", "companies": ["AAPL"], "fiscal_years": [2024]}
        )
    assert error.value.errors()[0]["loc"] == ("name",)


@pytest.mark.parametrize(
    ("filename", "content_type", "payload", "status"),
    [
        ("", "application/pdf", b"ignored", 422),
        ("../x.pdf", "application/pdf", b"ignored", 422),
        ("folder\\x.pdf", "application/pdf", b"ignored", 422),
        ("x\x00.pdf", "application/pdf", b"ignored", 422),
        ("x" * 252 + ".pdf", "application/pdf", b"ignored", 422),
        ("x.txt", "application/pdf", b"ignored", 422),
        ("x.pdf", "text/plain", b"ignored", 415),
        ("x.pdf", "application/pdf", b"", 422),
        ("x.pdf", "application/pdf", b"html", 415),
        ("x.pdf", "application/pdf", b"%PDF-1.4\n%%EOF" + b" " * 1024, 415),
    ],
)
def test_pdf_validation(
    filename: str, content_type: str, payload: bytes, status: int
) -> None:
    async def run() -> None:
        with SpooledTemporaryFile() as file:
            file.write(payload)
            file.seek(0)
            upload = UploadFile(
                file, filename=filename, headers=Headers({"content-type": content_type})
            )
            with pytest.raises(InvalidUpload) as error:
                await validate_pdf(upload)
            assert error.value.status == status

    asyncio.run(run())


def test_upload_envelope_and_spool(
    monkeypatch: pytest.MonkeyPatch, pdf_bytes: bytes
) -> None:
    spool_files = []
    real_spool = SpooledTemporaryFile

    def track_spool(*args, **kwargs):
        file = real_spool(*args, **kwargs)
        spool_files.append(file)
        return file

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", track_spool)
    owner_id = uuid4()
    url = f"/api/v1/workspaces/{uuid4()}/documents"
    stored = []

    class Session:
        async def rollback(self) -> None:
            return None

    async def authorize(*args) -> None:
        return None

    async def store(db, owner, workspace, pdf, storage):
        assert pdf.stream.tell() == 0
        stored.append(pdf.size)
        raise InvalidUpload(409, "Test stopped before persistence")

    monkeypatch.setattr(routes, "require_active_workspace", authorize)
    monkeypatch.setattr(routes.documents, "store_pdf", store)
    monkeypatch.setitem(app.dependency_overrides, get_session, Session)
    monkeypatch.setitem(
        app.dependency_overrides, get_existing_user_id, lambda: owner_id
    )

    def forbidden_storage():
        pytest.fail("Unexpected storage operation")

    monkeypatch.setitem(
        app.dependency_overrides, get_storage_factory, lambda: forbidden_storage
    )
    boundary = "test-boundary"
    headers = {"content-type": f"multipart/form-data; boundary={boundary}"}
    opening = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="report.PDF"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()
    closing = f"\r\n--{boundary}--\r\n".encode()
    exact = pdf_bytes[:-6] + b" " * (PDF_SIZE_LIMIT - len(pdf_bytes)) + pdf_bytes[-6:]

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post(url, content=b"plain")).status_code == 415
            assert (
                await client.post(url, content=opening + pdf_bytes, headers=headers)
            ).status_code == 400
            assert (
                await client.post(url, content=closing.lstrip(), headers=headers)
            ).status_code == 422
            for unsafe in (rb"C:\folder\report.pdf", rb"\\host\folder\report.pdf"):
                body = opening.replace(b"report.PDF", unsafe) + pdf_bytes + closing
                assert (
                    await client.post(url, content=body, headers=headers)
                ).status_code == 422
            duplicate = [
                ("file", ("first.pdf", pdf_bytes, "application/pdf")),
                ("file", ("second.pdf", pdf_bytes, "application/pdf")),
            ]
            assert (await client.post(url, files=duplicate)).status_code == 422
            assert (
                await client.post(
                    url, content=opening + exact + closing, headers=headers
                )
            ).status_code == 409
            assert (
                await client.post(
                    url, content=opening + exact + b" " + closing, headers=headers
                )
            ).status_code == 413
            assert (
                await client.post(
                    url,
                    content=b"",
                    headers={
                        **headers,
                        "content-length": str(routes.ENVELOPE_SIZE_LIMIT + 1),
                    },
                )
            ).status_code == 413

            async def oversized_chunks():
                yield opening + pdf_bytes + closing
                for _ in range(11):
                    yield b" " * (1024 * 1024)

            for extra in ({}, {"content-length": "1"}):
                response = await client.post(
                    url, content=oversized_chunks(), headers={**headers, **extra}
                )
                assert response.status_code == 413

            assert stored == [PDF_SIZE_LIMIT]
            assert len(spool_files) >= 5
            assert all(file.closed for file in spool_files)
            openapi = (await client.get("/openapi.json")).json()
            upload = openapi["paths"]["/api/v1/workspaces/{workspace_id}/documents"][
                "post"
            ]
            fields = upload["requestBody"]["content"]["multipart/form-data"]["schema"]
            assert fields["required"] == ["file"]

    asyncio.run(run())
