from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_user_id
from app.db.models import User
from app.db.session import get_session
from app.services.storage import StorageFactory, open_storage

Database = Annotated[AsyncSession, Depends(get_session)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


async def get_existing_user_id(
    user_id: Annotated[UUID, Depends(get_user_id)], db: Database
) -> UUID:
    if await db.scalar(select(User.id).where(User.id == user_id)) is None:
        raise HTTPException(
            401, "Invalid access token", headers={"WWW-Authenticate": "Bearer"}
        )
    return user_id


def get_storage_factory() -> StorageFactory:
    return open_storage


Owner = Annotated[UUID, Depends(get_existing_user_id)]
Storage = Annotated[StorageFactory, Depends(get_storage_factory)]
