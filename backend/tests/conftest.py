import os

import pytest
from alembic.config import Config
from sqlalchemy.engine import make_url

from alembic import command


@pytest.fixture(scope="session")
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
    for setting in (
        "RESEARCH_BACKGROUND_ENABLED",
        "RESEARCH_HOSTED_ENABLED",
        "M6_CACHE_ENABLED",
        "M6_RATE_LIMITS_ENABLED",
        "M6_TRACE_ENABLED",
    ):
        monkeypatch.setenv(setting, "false")


@pytest.fixture
def pdf_bytes() -> bytes:
    parts = [b"%PDF-1.4\n"]
    offsets = [0]
    for number, content in enumerate(
        (
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] >>",
        ),
        start=1,
    ):
        offsets.append(sum(map(len, parts)))
        parts.append(f"{number} 0 obj\n".encode() + content + b"\nendobj\n")
    xref = sum(map(len, parts))
    parts.append(b"xref\n0 4\n0000000000 65535 f \n")
    parts.extend(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    parts.append(
        f"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return b"".join(parts)


@pytest.fixture
def chroma_url(auth_env, monkeypatch):
    value = os.getenv("TEST_CHROMA_URL")
    if not value:
        pytest.fail("Set TEST_CHROMA_URL to an isolated Chroma instance")
    monkeypatch.setenv("CHROMA_URL", value)
    monkeypatch.setenv("RETRIEVAL_ENABLED", "true")
    monkeypatch.setenv("DOCUMENT_QA_ENABLED", "true")
    monkeypatch.setenv("ALLOW_HOSTED_PRIVATE_PDFS", "false")
    monkeypatch.setenv("ALLOW_HOSTED_PRIVATE_QA", "false")
    monkeypatch.setenv("INGESTION_ENABLED", "false")
    return value


@pytest.fixture
def m6_redis(auth_env, monkeypatch):
    from urllib.parse import urlsplit, urlunsplit

    value = os.getenv("TEST_M6_REDIS_URL")
    if not value:
        pytest.fail(
            "Set TEST_M6_REDIS_URL to a disposable Redis URL with database 10–13"
        )
    url = urlsplit(value)
    if url.scheme not in {"redis", "rediss"} or url.path not in {
        "/10",
        "/11",
        "/12",
        "/13",
    }:
        pytest.fail("Use Redis DB 10–13 on a disposable instance for M6")
    for name, offset in {
        "INGESTION_BROKER_URL": 0,
        "M6_CONTROL_URL": 1,
        "M6_CACHE_URL": 2,
    }.items():
        monkeypatch.setenv(
            name, urlunsplit(url._replace(path=f"/{int(url.path[1:]) + offset}"))
        )
    monkeypatch.setenv("RESEARCH_BACKGROUND_ENABLED", "true")
    return value
