from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from starlette.concurrency import run_in_threadpool

from app.core.config import AuthSettings

ACCESS_LIFETIME = timedelta(minutes=15)
REFRESH_LIFETIME = timedelta(days=7)
_hasher = PasswordHasher()
# Fixed hash of an unused dummy password, with the same cost as a real account.
DUMMY_HASH = "$argon2id$v=19$m=65536,t=3,p=4$VlfFDxVwEufKVfFweW8gpA$v1pKMcxmWoV8bvQg7pZHTrZQGdxMaoXxyVs6fXfJwUk"


def now() -> datetime:
    return datetime.now(UTC)


async def hash_password(password: str) -> str:
    return await run_in_threadpool(_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    try:
        return await run_in_threadpool(_hasher.verify, password_hash, password)
    except VerifyMismatchError:
        return False


def issue_access_token(user_id: UUID, settings: AuthSettings) -> str:
    issued = now()
    return jwt.encode(
        {
            "sub": str(user_id),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "iat": issued,
            "exp": issued + ACCESS_LIFETIME,
        },
        settings.signing_key,
        algorithm="HS256",
    )


def read_access_claims(token: str, settings: AuthSettings) -> tuple[UUID, float]:
    claims = jwt.decode(
        token,
        settings.signing_key,
        algorithms=["HS256"],
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        options={"require": ["sub", "iss", "aud", "iat", "exp"]},
    )
    return UUID(claims["sub"]), float(claims["exp"])


def read_access_token(token: str, settings: AuthSettings) -> UUID:
    return read_access_claims(token, settings)[0]


def new_refresh_token() -> str:
    return token_urlsafe(32)


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()
