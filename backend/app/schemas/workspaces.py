from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

FISCAL_YEARS = (2022, 2023, 2024)


def normalize_ticker(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


def validate_workspace_name(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Workspace names cannot contain NUL characters")
    return value


WorkspaceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
    AfterValidator(validate_workspace_name),
]
Ticker = Annotated[Literal["AAPL", "MSFT"], BeforeValidator(normalize_ticker)]
Selections = Annotated[list[Ticker], Field(min_length=1, max_length=2)]
FiscalYear = Annotated[StrictInt, Field(ge=FISCAL_YEARS[0], le=FISCAL_YEARS[-1])]
FiscalYears = Annotated[
    list[FiscalYear], Field(min_length=1, max_length=len(FISCAL_YEARS))
]


class WorkspacePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName | None = None
    companies: Selections | None = None
    fiscal_years: FiscalYears | None = None

    @field_validator("companies", "fiscal_years")
    @classmethod
    def unique_selection(cls, values: list | None) -> list | None:
        if values is not None and len(set(values)) != len(values):
            raise ValueError("Selections must be unique")
        return values

    @model_validator(mode="after")
    def require_changes(self) -> "WorkspacePatch":
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set
        ):
            raise ValueError("Supply at least one non-null field")
        return self


class WorkspaceCreate(WorkspacePatch):
    name: WorkspaceName
    companies: Selections
    fiscal_years: FiscalYears


class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticker: str
    name: str
    cik: str


class CompanyCatalog(BaseModel):
    companies: list[CompanyResponse]
    fiscal_years: list[int]


class WorkspaceResponse(BaseModel):
    id: UUID
    name: str
    companies: list[str]
    fiscal_years: list[int]
    status: str
    created_at: datetime
    updated_at: datetime


class WorkspaceList(BaseModel):
    items: list[WorkspaceResponse]


class PendingDeletion(BaseModel):
    id: UUID
    name: str
    deletion_started_at: datetime


class PendingDeletionList(BaseModel):
    items: list[PendingDeletion]
