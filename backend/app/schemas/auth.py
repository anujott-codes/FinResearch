from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, field_validator


class Credentials(BaseModel):
    email: EmailStr
    password: SecretStr

    @field_validator("email", mode="before")
    @classmethod
    def strip_email(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.lower()

    @classmethod
    def minimum_password_length(cls) -> int:
        return 1

    @field_validator("password")
    @classmethod
    def validate_length(cls, value: SecretStr) -> SecretStr:
        if not cls.minimum_password_length() <= len(value.get_secret_value()) <= 128:
            raise ValueError(
                f"Password must contain {cls.minimum_password_length()} to 128 characters"
            )
        return value


class Registration(Credentials):
    @classmethod
    def minimum_password_length(cls) -> int:
        return 15


class PublicUser(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
