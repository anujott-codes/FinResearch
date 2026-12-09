import asyncio
import hashlib
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from alembic.config import Config
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from alembic import command
from app.api.dependencies import get_storage_factory
from app.core import security
from app.core.config import AuthSettings
from app.db.models import Document, RefreshSession, User, Workspace, WorkspaceCompany
from app.main import app
from app.services import documents
from app.services.storage import StorageUnavailable

pytestmark = pytest.mark.postgres
ROOT = "/api/v1"
WORKSPACES = f"{ROOT}/workspaces"
SELECTION = {
    "name": " Scope ",
    "companies": ["msft", " aapl "],
    "fiscal_years": [2023, 2022],
}


class MemoryStorage:
    def __init__(self) -> None:
        self.objects = {}
        self.calls = []
        self.fail_put = False
        self.fail_delete_after = None

    async def put(self, key, stream, size, content_type) -> None:
        self.calls.append(("put", key))
        self.objects[key] = stream.read()
        if self.fail_put:
            raise StorageUnavailable

    async def delete(self, key) -> None:
        if self.fail_delete_after == 0:
            raise StorageUnavailable
        if self.fail_delete_after is not None:
            self.fail_delete_after -= 1
        self.calls.append(("delete", key))
        self.objects.pop(key, None)


@asynccontextmanager
async def api_client():
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        yield client


async def register(client) -> tuple[UUID, dict]:
    credentials = {
        "email": f"m2-{uuid4()}@example.com",
        "password": "dedicated workspace test password",
    }
    user = await client.post(f"{ROOT}/auth/register", json=credentials)
    assert user.status_code == 201
    login = await client.post(f"{ROOT}/auth/login", json=credentials)
    assert login.status_code == 200
    return UUID(user.json()["id"]), {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }


async def create(client, headers) -> str:
    result = await client.post(WORKSPACES, json=SELECTION, headers=headers)
    assert result.status_code == 201
    return f"{WORKSPACES}/{result.json()['id']}"


async def upload(client, url, owner, payload):
    return await client.post(
        f"{url}/documents",
        files={"file": ("sample.PDF", payload, "application/pdf")},
        headers=owner,
    )


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> MemoryStorage:
    adapter = MemoryStorage()

    @asynccontextmanager
    async def factory():
        yield adapter

    monkeypatch.setitem(app.dependency_overrides, get_storage_factory, lambda: factory)
    return adapter


def test_workspace_ownership_and_upload(auth_env, storage, pdf_bytes) -> None:
    async def run() -> None:
        async with api_client() as client:
            owner_id, owner = await register(client)
            _, foreign = await register(client)
            settings = AuthSettings()
            missing = security.issue_access_token(uuid4(), settings)
            invalid = [
                {},
                {"Authorization": "Bearer invalid"},
                {"Authorization": f"Bearer {missing}"},
            ]
            expired = jwt.decode(
                owner["Authorization"].removeprefix("Bearer "),
                options={"verify_signature": False},
            )
            expired["exp"] = int((datetime.now(UTC) - timedelta(minutes=1)).timestamp())
            token = jwt.encode(expired, settings.signing_key, algorithm="HS256")
            invalid.append({"Authorization": f"Bearer {token}"})
            for headers in invalid:
                resp = await client.get(f"{ROOT}/companies", headers=headers)
                assert resp.status_code == 401
                assert resp.headers["www-authenticate"] == "Bearer"
            catalog = (await client.get(f"{ROOT}/companies", headers=owner)).json()
            assert [(item["ticker"], item["cik"]) for item in catalog["companies"]] == [
                ("AAPL", "0000320193"),
                ("MSFT", "0000789019"),
            ]
            assert catalog["fiscal_years"] == [2022, 2023, 2024]

            url = await create(client, owner)
            second = await create(client, owner)
            listing = (
                await client.get(
                    WORKSPACES, headers=owner, params={"limit": 1, "offset": 1}
                )
            ).json()
            assert [item["id"] for item in listing["items"]] == [url.split("/")[-1]]
            assert (await client.get(WORKSPACES, headers=foreign)).json() == {
                "items": []
            }
            for method, suffix in [
                ("GET", ""),
                ("PATCH", ""),
                ("DELETE", ""),
                ("GET", "/documents"),
                ("POST", "/documents"),
            ]:
                kwargs = {"json": {"name": "no"}} if method == "PATCH" else {}
                response = await client.request(
                    method, url + suffix, headers=foreign, **kwargs
                )
                assert response.status_code == 404
                assert response.json() == {"detail": "Workspace not found"}
            assert not storage.calls
            no_bearer = await client.post(f"{url}/documents", content=b"must not parse")
            assert no_bearer.status_code == 401
            assert (await client.get(f"{url}/documents", headers=owner)).json() == {
                "items": [],
                "jobs": [],
            }

            resp = await upload(client, url, owner, pdf_bytes)
            assert resp.status_code == 201
            assert resp.headers["cache-control"] == "no-store"
            metadata = resp.json()
            assert set(metadata) == {
                "id",
                "workspace_id",
                "filename",
                "content_type",
                "size_bytes",
                "document_type",
                "status",
                "created_at",
            }
            assert metadata["filename"] == "sample.PDF"
            again = await upload(client, url, owner, pdf_bytes)
            assert again.status_code == 201 and again.json()["id"] != metadata["id"]
            patch = await client.patch(
                url, headers=owner, json={"fiscal_years": [2024]}
            )
            assert patch.status_code == 200
            assert patch.json()["companies"] == ["AAPL", "MSFT"]
            assert patch.json()["name"] == "Scope"
            assert patch.json()["fiscal_years"] == [2024]
            assert patch.json()["updated_at"] > patch.json()["created_at"]
            assert (await client.get(url, headers=owner)).json() == patch.json()
            docs = await client.get(f"{url}/documents?limit=1&offset=1", headers=owner)
            assert docs.json() == {
                "items": [
                    {
                        **metadata,
                        "ingestion_status": "not_requested",
                        "deletion_started_at": None,
                    }
                ],
                "jobs": [],
            }

            async with app.state.session_factory() as db:
                workspace_id = UUID(metadata["workspace_id"])
                workspace = await db.get(Workspace, workspace_id)
                assert workspace.owner_id == owner_id and workspace.index_version == 0
                pairs = (
                    await db.scalars(
                        select(WorkspaceCompany).where(
                            WorkspaceCompany.workspace_id == workspace_id
                        )
                    )
                ).all()
                assert len(pairs) == 2 and {pair.fiscal_year for pair in pairs} == {
                    2024
                }
                row = await db.get(Document, UUID(metadata["id"]))
                assert row.file_hash == hashlib.sha256(pdf_bytes).hexdigest()
                assert storage.objects[row.storage_key] == pdf_bytes
            assert (await client.delete(second, headers=owner)).status_code == 204
            assert (await client.delete(url, headers=owner)).status_code == 204
            assert (await client.delete(url, headers=owner)).status_code == 404
            assert not storage.objects
            async with app.state.session_factory() as db:
                assert await db.get(Workspace, workspace_id) is None
                assert await db.get(Document, UUID(metadata["id"])) is None
                assert not (
                    await db.scalars(
                        select(WorkspaceCompany).where(
                            WorkspaceCompany.workspace_id == workspace_id
                        )
                    )
                ).all()

    asyncio.run(run())


def test_pagination_offset_boundaries(auth_env, storage, pdf_bytes) -> None:
    async def run() -> None:
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            url = await create(client, owner)
            documents_url = f"{url}/documents"
            assert (await upload(client, url, owner, pdf_bytes)).status_code == 201
            for route in (WORKSPACES, documents_url):
                first = await client.get(
                    route, headers=owner, params={"limit": 1, "offset": 0}
                )
                assert first.status_code == 200
                assert len(first.json()["items"]) == 1
                for offset in (1, 2**63 - 1, 2**63):
                    response = await client.get(
                        route, headers=owner, params={"offset": offset}
                    )
                    assert response.status_code == 200
                    assert response.json()["items"] == []
                for offset in (-1, "invalid"):
                    response = await client.get(
                        route, headers=owner, params={"offset": offset}
                    )
                    assert response.status_code == 422
            overflow = {"offset": 2**63}
            assert (await client.get(WORKSPACES, params=overflow)).status_code == 401
            assert (
                await client.get(documents_url, headers=foreign, params=overflow)
            ).status_code == 404
            assert (
                await client.get(
                    f"{WORKSPACES}/{uuid4()}/documents", headers=owner, params=overflow
                )
            ).status_code == 404
            storage.fail_delete_after = 0
            assert (await client.delete(url, headers=owner)).status_code == 503
            assert (
                await client.get(documents_url, headers=owner, params=overflow)
            ).status_code == 404
            storage.fail_delete_after = None
            assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


def test_workspace_name_rejects_nul_without_mutations(auth_env) -> None:
    async def run() -> None:
        async with api_client() as client:
            _, owner = await register(client)
            expected = {
                "detail": [
                    {
                        "loc": ["body", "name"],
                        "type": "value_error",
                        "msg": "Invalid input",
                    }
                ]
            }
            rejected = await client.post(
                WORKSPACES, headers=owner, json={**SELECTION, "name": "bad\x00name"}
            )
            assert rejected.status_code == 422
            assert rejected.json() == expected
            assert (await client.get(WORKSPACES, headers=owner)).json() == {"items": []}

            url = await create(client, owner)
            before = (await client.get(url, headers=owner)).json()
            assert before["name"] == "Scope"
            rejected = await client.patch(
                url, headers=owner, json={"name": "bad\x00name", "companies": ["MSFT"]}
            )
            assert rejected.status_code == 422
            assert rejected.json() == expected
            assert (await client.get(url, headers=owner)).json() == before

            renamed = await client.patch(url, headers=owner, json={"name": " Renamed "})
            assert renamed.status_code == 200
            assert renamed.json()["name"] == "Renamed"
            assert renamed.json()["companies"] == before["companies"]
            assert renamed.json()["fiscal_years"] == before["fiscal_years"]
            assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


def test_storage_and_commit_failures_keep_reservations(
    auth_env, storage, pdf_bytes, monkeypatch
) -> None:
    original_commit = AsyncSession.commit

    async def fail_upload_commit(session):
        if any(
            isinstance(row, Document) and row.status == "uploaded"
            for row in session.dirty
        ):
            raise OperationalError("test failure", {}, OSError("test error"))
        await original_commit(session)

    async def run() -> None:
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            url = await create(client, owner)
            storage.fail_put = True
            failed = await upload(client, url, owner, pdf_bytes)
            assert failed.status_code == 503 and failed.json() == {
                "detail": "Storage unavailable"
            }
            storage.fail_put = False
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession, "commit", fail_upload_commit)
                failed = await upload(client, url, owner, pdf_bytes)
                assert failed.status_code == 503 and failed.json() == {
                    "detail": "Database unavailable"
                }
            assert (await client.get(f"{url}/documents", headers=owner)).json() == {
                "items": [],
                "jobs": [],
            }
            assert len(storage.objects) == 2
            workspace_id = UUID(url.split("/")[-1])
            async with app.state.session_factory() as db:
                rows = (
                    await db.scalars(
                        select(Document).where(Document.workspace_id == workspace_id)
                    )
                ).all()
                assert len(rows) == 2 and {row.status for row in rows} == {"uploading"}
            storage.fail_delete_after = 1
            assert (await client.delete(url, headers=owner)).status_code == 503
            assert len(storage.objects) == 1
            assert (await client.get(url, headers=owner)).status_code == 404
            assert (await client.get(WORKSPACES, headers=owner)).json() == {"items": []}
            assert (
                await client.get(f"{url}/documents", headers=owner)
            ).status_code == 404
            assert (await client.delete(url, headers=foreign)).status_code == 404
            async with app.state.session_factory() as db:
                assert (
                    await db.get(Workspace, workspace_id)
                ).deletion_started_at is not None
                assert (
                    len(
                        (
                            await db.scalars(
                                select(Document).where(
                                    Document.workspace_id == workspace_id
                                )
                            )
                        ).all()
                    )
                    == 2
                )
            storage.fail_delete_after = None
            assert (await client.delete(url, headers=owner)).status_code == 204
            assert not storage.objects

    asyncio.run(run())


@pytest.mark.parametrize("delete_first", [True, False])
def test_upload_delete_ordering(
    auth_env, storage, pdf_bytes, monkeypatch, delete_first
) -> None:
    async def run() -> None:
        pause = asyncio.Event()
        release = asyncio.Event()
        deletion_entered = asyncio.Event()
        original_put = storage.put
        original_lock = documents.lock_workspace
        count = 0

        async def lock(*args, **kwargs):
            nonlocal count
            count += 1
            if delete_first and count == 2:
                pause.set()
                await release.wait()
            return await original_lock(*args, **kwargs)

        async def put(*args):
            if not delete_first:
                pause.set()
                await release.wait()
            await original_put(*args)

        from app.services import workspaces

        async def deletion_lock(*args, **kwargs):
            deletion_entered.set()
            return await original_lock(*args, **kwargs)

        monkeypatch.setattr(documents, "lock_workspace", lock)
        monkeypatch.setattr(workspaces, "lock_workspace", deletion_lock)
        monkeypatch.setattr(storage, "put", put)
        async with api_client() as client:
            _, owner = await register(client)
            url = await create(client, owner)
            async with asyncio.timeout(10):
                uploading = asyncio.create_task(upload(client, url, owner, pdf_bytes))
                try:
                    await pause.wait()
                    deleting = asyncio.create_task(client.delete(url, headers=owner))
                    await deletion_entered.wait()
                    if delete_first:
                        assert (await deleting).status_code == 204
                    else:
                        assert not deleting.done()
                finally:
                    release.set()
                assert (await uploading).status_code == (404 if delete_first else 201)
                assert (await deleting).status_code == 204
            assert not storage.objects
            assert (
                any(operation == "put" for operation, _ in storage.calls)
                is not delete_first
            )

    asyncio.run(run())


def test_m2_migration_round_trip_preserves_m1(database_url, monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    config = Config("alembic.ini")
    owner_id, refresh_id = uuid4(), uuid4()

    async def check(*, seed=False, clean=False) -> None:
        engine = create_async_engine(database_url)
        try:
            async with AsyncSession(engine) as db:
                if seed:
                    db.add(
                        User(
                            id=owner_id,
                            email=f"{owner_id}@example.com",
                            password_hash="fixture",
                        )
                    )
                    await db.flush()
                    db.add(
                        RefreshSession(
                            id=refresh_id,
                            user_id=owner_id,
                            family_id=uuid4(),
                            token_hash=owner_id.hex,
                            expires_at=datetime.now(UTC),
                        )
                    )
                    await db.commit()
                assert await db.get(User, owner_id) is not None
                assert await db.get(RefreshSession, refresh_id) is not None
                if clean:
                    await db.execute(delete(User).where(User.id == owner_id))
                    await db.commit()
        finally:
            await engine.dispose()

    command.downgrade(config, "0002_refresh_sessions")
    try:
        asyncio.run(check(seed=True))
        command.upgrade(config, "head")
        asyncio.run(check())
        command.downgrade(config, "0002_refresh_sessions")
        asyncio.run(check())
    finally:
        command.upgrade(config, "head")
    command.check(config)
    asyncio.run(check(clean=True))


def test_workspace_and_document_constraints(auth_env, storage) -> None:
    from sqlalchemy.exc import IntegrityError

    async def run() -> None:
        async with api_client() as client:
            owner_id, owner = await register(client)
            url = await create(client, owner)
            workspace_id = UUID(url.rsplit("/", 1)[-1])
            async with app.state.session_factory() as db:
                company_id, year = (
                    await db.execute(
                        select(
                            WorkspaceCompany.company_id, WorkspaceCompany.fiscal_year
                        )
                        .where(WorkspaceCompany.workspace_id == workspace_id)
                        .limit(1)
                    )
                ).one()
                for bad_year, expected in [
                    (year, "workspace_companies_pkey"),
                    (2025, "ck_workspace_companies_fiscal_year"),
                ]:
                    with pytest.raises(IntegrityError, match=expected):
                        async with db.begin_nested():
                            db.add(
                                WorkspaceCompany(
                                    workspace_id=workspace_id,
                                    company_id=company_id,
                                    fiscal_year=bad_year,
                                )
                            )
                            await db.flush()
                with pytest.raises(IntegrityError, match="workspaces_owner_id_fkey"):
                    async with db.begin_nested():
                        await db.execute(delete(User).where(User.id == owner_id))
                with pytest.raises(IntegrityError, match="ck_documents_size"):
                    async with db.begin_nested():
                        db.add(
                            Document(
                                workspace_id=workspace_id,
                                document_type="uploaded_pdf",
                                content_type="application/pdf",
                                filename="sample.pdf",
                                size_bytes=0,
                                status="uploading",
                                storage_key=f"test/{uuid4()}",
                                file_hash="0" * 64,
                            )
                        )
                        await db.flush()
            assert (await client.delete(url, headers=owner)).status_code == 204

    asyncio.run(run())


def test_pending_deletion_is_owner_only_and_recoverable(auth_env, storage, pdf_bytes):
    async def run():
        async with api_client() as client:
            _, owner = await register(client)
            _, stranger = await register(client)
            base = await create(client, owner)
            status = f"{base}/deletion"
            pending = f"{WORKSPACES}/deletions"
            assert (await client.get(status, headers=owner)).status_code == 404
            assert (await upload(client, base, owner, pdf_bytes)).status_code == 201
            storage.fail_delete_after = 0
            assert (await client.delete(base, headers=owner)).status_code == 503
            for path in (base, f"{base}/documents", f"{base}/research"):
                assert (await client.get(path, headers=owner)).status_code == 404
            result = await client.get(status, headers=owner)
            assert result.headers["cache-control"] == "no-store"
            assert set(result.json()) == {"id", "name", "deletion_started_at"}
            assert (await client.get(pending, headers=owner)).json()["items"] == [
                result.json()
            ]
            assert (
                await client.get(pending, headers=owner, params={"offset": 1})
            ).json()["items"] == []
            assert (await client.get(pending, headers=stranger)).json()["items"] == []
            assert (await client.get(status, headers=stranger)).status_code == 404
            assert (await client.delete(base, headers=stranger)).status_code == 404
            storage.fail_delete_after = None
            retries = await asyncio.gather(
                client.delete(base, headers=owner), client.delete(base, headers=owner)
            )
            assert sorted(result.status_code for result in retries) == [204, 404]
            assert (await client.get(status, headers=owner)).status_code == 404
            assert not (await client.get(pending, headers=owner)).json()["items"]

    asyncio.run(run())
