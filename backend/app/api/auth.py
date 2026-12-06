from typing import Annotated
from uuid import UUID

import jwt
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.config import AuthSettings
from app.db.models import User
from app.db.session import get_session
from app.schemas.auth import Credentials, PublicUser, Registration, TokenResponse
from app.services import auth
from app.services.rate_limits import login_limits

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
COOKIE = "finresearch_refresh"
COOKIE_PATH = "/api/v1/auth"
bearer = HTTPBearer(auto_error=False)


def get_auth_settings() -> AuthSettings:
    try:
        return AuthSettings()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(503, "Authentication unavailable") from exc


Settings = Annotated[AuthSettings, Depends(get_auth_settings)]
Database = Annotated[AsyncSession, Depends(get_session)]
RefreshCookie = Annotated[str | None, Cookie(alias=COOKIE)]


def _check_origin(request: Request, settings: AuthSettings, *, required: bool) -> None:
    origins = request.headers.getlist("origin")
    if not origins and not required:
        return
    if len(origins) != 1 or origins[0] not in settings.auth_allowed_origins:
        raise HTTPException(403, "Origin not allowed")


def _session_response(
    response: Response, token: auth.SessionToken, settings: AuthSettings
) -> TokenResponse:
    response.set_cookie(
        COOKIE,
        token.value,
        max_age=max(0, int((token.expires_at - security.now()).total_seconds())),
        expires=token.expires_at,
        path=COOKIE_PATH,
        secure=settings.app_env == "production",
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=security.issue_access_token(token.user_id, settings)
    )


@router.post("/register", status_code=201)
async def register(body: Registration, db: Database) -> PublicUser:
    try:
        user = await auth.register(db, body.email, body.password.get_secret_value())
    except auth.DuplicateEmail as exc:
        raise HTTPException(409, "Email already registered") from exc
    return PublicUser.model_validate(user)


@router.post("/login")
async def login(
    body: Credentials,
    request: Request,
    response: Response,
    settings: Settings,
    db: Database,
) -> TokenResponse:
    _check_origin(request, settings, required=False)
    await login_limits(
        request,
        body.email,
        settings.signing_key,
        production=settings.app_env == "production",
    )
    token = await auth.login(db, body.email, body.password.get_secret_value())
    if token is None:
        raise HTTPException(401, "Invalid credentials")
    return _session_response(response, token, settings)


def get_access_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Settings,
) -> tuple[UUID, float]:
    error = HTTPException(
        401, "Invalid access token", headers={"WWW-Authenticate": "Bearer"}
    )
    if credentials is None:
        raise error
    try:
        return security.read_access_claims(credentials.credentials, settings)
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise error from exc


Access = Annotated[tuple[UUID, float], Depends(get_access_claims)]


def get_user_id(claims: Access) -> UUID:
    return claims[0]


@router.get("/me")
async def me(
    user_id: Annotated[UUID, Depends(get_user_id)], db: Database
) -> PublicUser:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(
            401, "Invalid access token", headers={"WWW-Authenticate": "Bearer"}
        )
    return PublicUser.model_validate(user)


@router.post("/refresh")
async def refresh(
    request: Request,
    response: Response,
    settings: Settings,
    db: Database,
    cookie: RefreshCookie = None,
) -> TokenResponse:
    _check_origin(request, settings, required=True)
    token = await auth.refresh(db, cookie) if cookie else None
    if token is None:
        raise HTTPException(401, "Invalid refresh token")
    return _session_response(response, token, settings)


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    settings: Settings,
    db: Database,
    cookie: RefreshCookie = None,
) -> None:
    _check_origin(request, settings, required=True)
    if cookie:
        await auth.logout(db, cookie)
    response.delete_cookie(
        COOKIE,
        path=COOKIE_PATH,
        secure=settings.app_env == "production",
        httponly=True,
        samesite="lax",
    )
