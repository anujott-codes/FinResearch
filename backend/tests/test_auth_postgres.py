import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import jwt
import pytest
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from alembic import command
from app.core import security
from app.core.config import AuthSettings
from app.db.models import RefreshSession, User
from app.main import app

ORIGIN = {"Origin": "http://127.0.0.1:8000"}
COOKIE = "finresearch_refresh"
BASE = "/api/v1/auth"
PASSWORD = "a suitable test password"
pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def database_url() -> str:
    value = os.getenv("TEST_DATABASE_URL")
    if not value:
        pytest.fail("Set TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    url = make_url(value)
    if url.drivername != "postgresql+asyncpg" or not (url.database or "").endswith(
        "_test"
    ):
        pytest.fail("TEST_DATABASE_URL must use asyncpg and a database ending in _test")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", value)
        config = Config("alembic.ini")
        command.upgrade(config, "head")
        command.downgrade(config, "base")
        command.upgrade(config, "head")
        command.check(config)
        yield value


@pytest.fixture
def auth_env(monkeypatch: pytest.MonkeyPatch, database_url: str) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("JWT_SECRET_HEX", "12" * 32)
    monkeypatch.setenv("AUTH_ALLOWED_ORIGINS", '["http://127.0.0.1:8000"]')
    monkeypatch.setenv("APP_ENV", "local")


def test_registration_and_login(auth_env: None) -> None:
    async def run() -> None:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
            ) as client,
        ):
            email = f"{uuid4().hex}@example.com"
            first, second = await asyncio.gather(
                client.post(
                    f"{BASE}/register", json={"email": email, "password": PASSWORD}
                ),
                client.post(
                    f"{BASE}/register",
                    json={"email": f" {email.upper()} ", "password": PASSWORD},
                ),
            )
            assert sorted([first.status_code, second.status_code]) == [201, 409]
            created = first if first.status_code == 201 else second
            assert set(created.json()) == {"id", "email", "created_at"}
            assert created.json()["email"] == email

            invalid = await client.post(
                f"{BASE}/register", json={"email": "bad", "password": "hide-me"}
            )
            assert invalid.status_code == 422 and "hide-me" not in invalid.text

            login = await client.post(
                f"{BASE}/login", json={"email": email.upper(), "password": PASSWORD}
            )
            assert login.status_code == 200
            assert login.headers["cache-control"] == "no-store"
            assert login.json()["token_type"] == "bearer"
            cookie = login.cookies[COOKIE]
            assert "HttpOnly" in login.headers["set-cookie"]
            assert "SameSite=lax" in login.headers["set-cookie"]
            assert "Path=/api/v1/auth" in login.headers["set-cookie"]
            assert "; Secure" not in login.headers["set-cookie"]
            access = login.json()["access_token"]
            me = await client.get(
                f"{BASE}/me", headers={"Authorization": f"Bearer {access}"}
            )
            assert me.json() == created.json()

            for credentials in (
                {"email": email, "password": "wrong"},
                {"email": "unknown@example.com", "password": "wrong"},
            ):
                denied = await client.post(f"{BASE}/login", json=credentials)
                assert denied.status_code == 401
                assert denied.json() == {"detail": "Invalid credentials"}

            settings = AuthSettings()
            claims = jwt.decode(
                access,
                settings.signing_key,
                algorithms=["HS256"],
                audience=settings.jwt_audience,
                issuer=settings.jwt_issuer,
            )
            assert claims["exp"] - claims["iat"] == 900
            invalid_tokens = [
                "malformed",
                jwt.encode(claims, b"x" * 32, algorithm="HS256"),
                *(
                    jwt.encode(claims | patch, settings.signing_key, algorithm="HS256")
                    for patch in (
                        {"exp": 0},
                        {"iss": "other"},
                        {"aud": "other"},
                        {"sub": "invalid"},
                        {"sub": str(uuid4())},
                    )
                ),
            ]
            for headers in [
                {},
                *({"Authorization": f"Bearer {token}"} for token in invalid_tokens),
            ]:
                denied = await client.get(f"{BASE}/me", headers=headers)
                assert denied.status_code == 401
                assert denied.headers["www-authenticate"] == "Bearer"

            async with app.state.session_factory() as session:
                assert await session.scalar(text("SELECT 1")) == 1
                user = await session.scalar(select(User).where(User.email == email))
                assert user is not None and user.password_hash.startswith("$argon2id$")
                stored = await session.scalar(
                    select(RefreshSession).where(RefreshSession.user_id == user.id)
                )
                assert stored is not None and stored.token_hash == security.token_hash(
                    cookie
                )
                assert stored.created_at.tzinfo is not None
                assert abs(
                    stored.expires_at - stored.created_at - timedelta(days=7)
                ) < timedelta(seconds=2)

    asyncio.run(run())


def test_refresh_replay_expiry_and_logout(
    auth_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="https://127.0.0.1:8000",
            ) as client,
        ):
            email = f"{uuid4().hex}@example.com"
            credentials = {"email": email, "password": PASSWORD}
            assert (
                await client.post(f"{BASE}/register", json=credentials)
            ).status_code == 201
            monkeypatch.setenv("APP_ENV", "production")

            async def login() -> str:
                response = await client.post(f"{BASE}/login", json=credentials)
                assert response.status_code == 200
                assert "; Secure" in response.headers["set-cookie"]
                return response.cookies[COOKIE]

            async def post(
                path: str, token: str, origin: dict[str, str] = ORIGIN
            ) -> httpx.Response:
                headers = {**origin, "Cookie": f"{COOKIE}={token}"}
                return await client.post(f"{BASE}/{path}", headers=headers)

            start = datetime.now(UTC)
            monkeypatch.setattr(security, "now", lambda: start)
            original, other_family = await login(), await login()
            for origin in (
                {},
                {"Origin": "null"},
                {"Origin": "https://elsewhere.example"},
            ):
                for path in ("refresh", "logout"):
                    assert (await post(path, original, origin)).status_code == 403

            first, second = await asyncio.gather(
                post("refresh", original), post("refresh", original)
            )
            assert sorted([first.status_code, second.status_code]) == [200, 401]
            replacement = (first if first.status_code == 200 else second).cookies[
                COOKIE
            ]
            assert (await post("refresh", replacement)).status_code == 401
            rotated = await post("refresh", other_family)
            assert rotated.status_code == 200
            latest = rotated.cookies[COOKIE]
            assert (await post("refresh", other_family)).status_code == 401
            assert (await post("refresh", latest)).status_code == 401

            active = await login()
            result = await post("logout", active)
            assert (
                result.status_code == 204
                and "Max-Age=0" in result.headers["set-cookie"]
            )
            assert result.content == b""
            assert (await post("logout", active)).status_code == 204
            assert (await post("logout", "")).status_code == 204
            assert (await post("refresh", active)).status_code == 401

            expiring = await login()
            monkeypatch.setattr(security, "now", lambda: start + timedelta(days=6))
            rotated = await post("refresh", expiring)
            assert rotated.status_code == 200
            monkeypatch.setattr(security, "now", lambda: start + timedelta(days=7))
            assert (await post("refresh", rotated.cookies[COOKIE])).status_code == 401

    asyncio.run(run())
