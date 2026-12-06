from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def check_database_url(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
        except (ArgumentError, ValueError):
            raise ValueError("Invalid DATABASE_URL") from None
        if url.drivername != "postgresql+asyncpg" or not url.database:
            raise ValueError(
                "DATABASE_URL must select a PostgreSQL database via asyncpg"
            )
        return value


class AuthSettings(BaseSettings):
    model_config = DatabaseSettings.model_config

    jwt_secret_hex: SecretStr
    jwt_issuer: Annotated[str, Field(min_length=1)] = "finresearch"
    jwt_audience: Annotated[str, Field(min_length=1)] = "finresearch-api"
    app_env: Literal["local", "production"] = "production"
    auth_allowed_origins: Annotated[list[str], Field(min_length=1)]

    @field_validator("jwt_secret_hex")
    @classmethod
    def check_key(cls, value: SecretStr) -> SecretStr:
        try:
            if len(bytes.fromhex(value.get_secret_value())) >= 32:
                return value
        except ValueError:
            pass
        raise ValueError("JWT_SECRET_HEX must encode at least 32 bytes")

    @field_validator("auth_allowed_origins")
    @classmethod
    def check_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            parts = urlsplit(origin)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username is not None
                or origin != f"{parts.scheme}://{parts.netloc}"
            ):
                raise ValueError("Origins must be exact HTTP(S) origins")
        return origins

    @property
    def signing_key(self) -> bytes:
        return bytes.fromhex(self.jwt_secret_hex.get_secret_value())


class StorageSettings(BaseSettings):
    model_config = DatabaseSettings.model_config

    storage_mode: Literal["minio", "aws"] = "minio"
    storage_endpoint_url: str = ""
    storage_region: Annotated[str, Field(min_length=1)] = "us-east-1"
    storage_bucket: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")]
    storage_access_key_id: SecretStr = SecretStr("")
    storage_secret_access_key: SecretStr = SecretStr("")

    @field_validator("storage_endpoint_url")
    @classmethod
    def check_endpoint(cls, value: str) -> str:
        if not value:
            return value
        return cls.check_http_origin(value)

    @staticmethod
    def check_http_origin(value: str) -> str:
        endpoint = urlsplit(value)
        if (
            endpoint.scheme not in {"http", "https"}
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("Storage endpoint must be an HTTP(S) origin")
        _ = endpoint.port
        return value

    @model_validator(mode="after")
    def check_storage_mode(self):
        has_key = bool(self.storage_access_key_id.get_secret_value().strip())
        has_secret = bool(self.storage_secret_access_key.get_secret_value().strip())
        if self.storage_mode == "minio" and not (
            self.storage_endpoint_url and has_key and has_secret
        ):
            raise ValueError("MinIO needs an endpoint and both storage credentials")
        if self.storage_mode == "aws" and (
            self.storage_endpoint_url or has_key or has_secret
        ):
            raise ValueError("AWS storage uses the SDK endpoint and credential chain")
        return self


class ChromaSettings(BaseSettings):
    model_config = DatabaseSettings.model_config

    chroma_url: str = "http://127.0.0.1:8001"

    @field_validator("chroma_url")
    @classmethod
    def check_chroma_url(cls, value: str) -> str:
        return StorageSettings.check_http_origin(value).rstrip("/")


class IngestionSettings(ChromaSettings):
    ingestion_enabled: bool = False
    ingestion_broker_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    ingestion_cache_url: SecretStr = SecretStr("redis://127.0.0.1:6379/1")
    sec_user_agent: str = ""
    gemini_api_key: SecretStr = SecretStr("")
    allow_hosted_private_pdfs: bool = False

    @field_validator("ingestion_broker_url", "ingestion_cache_url")
    @classmethod
    def check_redis_url(cls, value: SecretStr) -> SecretStr:
        url = urlsplit(value.get_secret_value())
        if url.scheme not in {"redis", "rediss"} or not url.hostname:
            raise ValueError("Expected a Redis URL")
        if url.path and not url.path[1:].isdigit():
            raise ValueError("Invalid Redis database")
        return value

    @field_validator("sec_user_agent")
    @classmethod
    def check_sec_user_agent(cls, value: str) -> str:
        if value and (
            "@" not in value
            or " " not in value
            or not value.isascii()
            or not value.isprintable()
        ):
            raise ValueError(
                "SEC_USER_AGENT must identify the application and an email contact"
            )
        return value


class RetrievalSettings(ChromaSettings):
    retrieval_enabled: bool = False
    retrieval_mode: Literal["dense", "hybrid", "reranked"] = "hybrid"
    retrieval_reranker_cache_dir: str = ""
    document_qa_enabled: bool = False
    document_qa_model: Annotated[str, Field(pattern=r"^(?:gemini-[a-z0-9.-]+)?$")] = ""
    gemini_api_key: SecretStr = SecretStr("")
    allow_hosted_private_pdfs: bool = False
    allow_hosted_private_qa: bool = False


class ResearchSettings(BaseSettings):
    model_config = DatabaseSettings.model_config

    research_hosted_enabled: bool = False
    research_model: Annotated[str, Field(pattern=r"^(?:gemini-[a-z0-9.-]+)?$")] = ""
    gemini_api_key: SecretStr = SecretStr("")


class OperationsSettings(BaseSettings):
    model_config = DatabaseSettings.model_config

    research_background_enabled: bool = False
    m6_cache_enabled: bool = False
    m6_rate_limits_enabled: bool = False
    m6_cache_url: SecretStr = SecretStr("redis://127.0.0.1:6379/2")
    m6_control_url: SecretStr = SecretStr("redis://127.0.0.1:6379/3")
    m6_stream_capacity: Annotated[int, Field(ge=1, le=100)] = 20
    m6_login_ip_limit: Annotated[int, Field(ge=1)] = 30
    m6_login_account_limit: Annotated[int, Field(ge=1)] = 5
    m6_document_limit: Annotated[int, Field(ge=1)] = 30
    m6_query_limit: Annotated[int, Field(ge=1)] = 10
    m6_report_limit: Annotated[int, Field(ge=1)] = 5
    m6_trace_enabled: bool = False
    m6_trace_url: str = ""
    m6_trace_public_key: SecretStr = SecretStr("")
    m6_trace_secret_key: SecretStr = SecretStr("")

    @field_validator("m6_cache_url", "m6_control_url")
    @classmethod
    def check_redis(cls, value: SecretStr) -> SecretStr:
        return IngestionSettings.check_redis_url(value)
