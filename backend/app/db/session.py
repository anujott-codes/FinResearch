from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import DatabaseSettings


@asynccontextmanager
async def standalone_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        DatabaseSettings().database_url.get_secret_value(),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"timeout": 5},
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = None
    app.state.session_factory = None
    try:
        settings = DatabaseSettings()
        engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={"timeout": 5},
        )
        app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    except ValueError:
        # A health-only launch is supported. Database routes return 503.
        pass
    try:
        yield
    finally:
        if engine is not None:
            await engine.dispose()


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] | None = request.app.state.session_factory
    if factory is None:
        raise HTTPException(503, "Database unavailable")
    async with factory() as session:
        yield session
