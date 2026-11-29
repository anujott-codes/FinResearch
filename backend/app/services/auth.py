from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.db.models import RefreshSession, User


class DuplicateEmail(Exception):
    pass


@dataclass(frozen=True)
class SessionToken:
    user_id: UUID
    value: str
    expires_at: datetime


async def register(db: AsyncSession, email: str, password: str) -> User:
    password_hash = await security.hash_password(password)
    user = User(email=email, password_hash=password_hash)
    try:
        async with db.begin():
            db.add(user)
            await db.flush()
    except IntegrityError as exc:
        # asyncpg exposes the name on the underlying PostgreSQL error.
        cause = exc.orig.__cause__
        if getattr(cause, "constraint_name", None) == "uq_users_email":
            raise DuplicateEmail from exc
        raise
    return user


def _insert_token(
    db: AsyncSession, user_id: UUID, family_id: UUID, expires_at: datetime
) -> SessionToken:
    value = security.new_refresh_token()
    db.add(
        RefreshSession(
            user_id=user_id,
            family_id=family_id,
            token_hash=security.token_hash(value),
            expires_at=expires_at,
        )
    )
    return SessionToken(user_id, value, expires_at)


async def login(db: AsyncSession, email: str, password: str) -> SessionToken | None:
    async with db.begin():
        user = await db.scalar(select(User).where(User.email == email))

    password_hash = user.password_hash if user else security.DUMMY_HASH
    valid = await security.verify_password(password_hash, password)
    if not valid or user is None:
        return None

    async with db.begin():
        return _insert_token(
            db, user.id, uuid4(), security.now() + security.REFRESH_LIFETIME
        )


async def _lock_session(db: AsyncSession, value: str) -> RefreshSession | None:
    digest = security.token_hash(value)
    user_id = await db.scalar(
        select(RefreshSession.user_id).where(RefreshSession.token_hash == digest)
    )
    if user_id is None:
        return None
    owner = await db.scalar(select(User.id).where(User.id == user_id).with_for_update())
    if owner is None:
        return None
    # Read state after waiting for any other request holding the user lock.
    return await db.scalar(
        select(RefreshSession).where(RefreshSession.token_hash == digest)
    )


async def refresh(db: AsyncSession, value: str) -> SessionToken | None:
    async with db.begin():
        session = await _lock_session(db, value)
        now = security.now()
        if session is None or session.expires_at <= now:
            return None
        if session.rotated_at is not None:
            await db.execute(
                update(RefreshSession)
                .where(
                    RefreshSession.family_id == session.family_id,
                    RefreshSession.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return None
        if session.revoked_at is not None:
            return None
        session.revoked_at = session.rotated_at = now
        return _insert_token(db, session.user_id, session.family_id, session.expires_at)


async def logout(db: AsyncSession, value: str) -> None:
    async with db.begin():
        session = await _lock_session(db, value)
        if session is not None and session.revoked_at is None:
            session.revoked_at = security.now()
