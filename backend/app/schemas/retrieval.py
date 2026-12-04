from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
)

from app.schemas.workspaces import FiscalYears, Selections

Mode = Literal["dense", "hybrid", "reranked"]
DocumentType = Literal["sec_10k", "uploaded_pdf"]
Question = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=1000
    ),
]
Section = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200),
]
TopK = Annotated[StrictInt, Field(ge=1, le=5)]


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    companies: Selections | None = None
    fiscal_years: FiscalYears | None = None
    document_type: DocumentType | None = None
    section: Section | None = None

    @field_validator("companies", "fiscal_years")
    @classmethod
    def unique(cls, values: list | None) -> list | None:
        if values is not None and len(set(values)) != len(values):
            raise ValueError("Filter values must be unique")
        return values

    @field_validator("section")
    @classmethod
    def normalize_section(cls, value: str | None) -> str | None:
        return value.casefold() if value else None


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Question
    filters: Filters = Field(default_factory=Filters)
    mode: Mode | None = None
    top_k: TopK = 5


class PassageSource(BaseModel):
    url: str | None = None
    anchor: str | None = None
    filename: str | None = None
    page: int | None = None


class Passage(BaseModel):
    evidence_id: UUID
    document_id: UUID
    document_type: DocumentType
    ticker: str | None
    fiscal_year: int | None
    section: str | None
    content: str
    source: PassageSource


@dataclass(frozen=True)
class CanonicalPassage:
    passage: Passage
    content_hash: str


class SearchResponse(BaseModel):
    mode: Mode
    index_version: int
    passages: list[Passage]


class Support(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: UUID
    quote: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)
    ]


class Statement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    supports: Annotated[list[Support], Field(min_length=1, max_length=3)]


class GeneratedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["answered", "insufficient_evidence"]
    statements: Annotated[list[Statement], Field(max_length=5)]


class AnswerResponse(GeneratedAnswer):
    mode: Mode
    index_version: int
    citations: list[Passage]
