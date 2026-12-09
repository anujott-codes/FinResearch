from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from app.schemas.retrieval import SearchRequest
from app.schemas.workspaces import FiscalYears, Selections, Ticker

Metric = Literal[
    "revenue", "net_income", "operating_income", "total_assets", "total_liabilities"
]
Operation = Literal[
    "revenue_yoy", "net_profit_margin", "operating_margin", "revenue_cagr"
]
NumericalMetric = Metric | Operation
Outcome = Literal["complete", "partial", "insufficient_evidence"]
GapCode = Literal[
    "missing_fact",
    "conflicting_fact",
    "incompatible_inputs",
    "invalid_domain",
    "out_of_scope",
    "prior_period_outside_dataset",
    "no_passage",
    "insufficient_evidence",
    "budget_exhausted",
    "dependency_unavailable",
    "unsupported_document_type",
]
Intent = Literal["financial", "qualitative", "comparative", "clarification"]
ClarificationCode = Literal[
    "clarify_scope", "conflicting_filters", "unsupported_question"
]
ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
ExcerptText = Annotated[str, StringConstraints(min_length=1, max_length=700)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueryRequest(SearchRequest):
    workflow: Literal["research"] | None = None


class Plan(StrictModel):
    intent: Intent
    companies: Selections | None = None
    years: FiscalYears | None = None
    metrics: Annotated[list[NumericalMetric], Field(max_length=9)] = Field(
        default_factory=list
    )
    topic: ShortText | None = None
    risks: bool = False
    clarification: ClarificationCode | None = None


class ExcerptChoice(StrictModel):
    target_id: Annotated[int, Field(strict=True, ge=1, le=66)]
    excerpt_ids: Annotated[
        list[Annotated[int, Field(strict=True, ge=1, le=100)]], Field(max_length=3)
    ]


class ExcerptSelection(StrictModel):
    choices: Annotated[list[ExcerptChoice], Field(max_length=12)]


class Target(StrictModel):
    id: int
    ticker: Ticker
    year: int
    metric: NumericalMetric | Literal["document"]
    start_year: int | None = None
    document_topic: Literal["risk", "business"] | None = None


class Gap(StrictModel):
    target_id: int
    code: GapCode
    dependency: int | None = None


class FactCitation(StrictModel):
    kind: Literal["fact"] = "fact"
    id: UUID
    fact_id: UUID
    ticker: Ticker
    fiscal_year: int
    metric: Metric
    value: str
    unit: Literal["USD"] = "USD"
    period_start: date | None
    period_end: date
    taxonomy: str
    concept: str
    accession: str
    form: str
    filed_date: date
    url: str


class ChunkCitation(StrictModel):
    kind: Literal["chunk"] = "chunk"
    id: UUID
    chunk_id: UUID
    document_id: UUID
    ticker: Ticker
    fiscal_year: int
    section: str | None
    url: str
    anchor: str | None


Citation = Annotated[FactCitation | ChunkCitation, Field(discriminator="kind")]


class FinancialValue(StrictModel):
    target_id: int
    value: str
    unit: Literal["USD", "percent"]
    citation_ids: list[UUID]
    period_end: date


class Excerpt(StrictModel):
    target_id: int
    text: ExcerptText
    citation_id: UUID


class NarrativeClaim(StrictModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=420)
    ]
    excerpt_ids: Annotated[
        list[Annotated[int, Field(strict=True, ge=1, le=36)]],
        Field(min_length=1, max_length=4),
    ]


class NarrativeDraft(StrictModel):
    claims: Annotated[list[NarrativeClaim], Field(max_length=8)]


class NarrativeReview(StrictModel):
    accepted_ids: Annotated[
        list[Annotated[int, Field(strict=True, ge=1, le=8)]], Field(max_length=8)
    ]


class EvidenceResult(StrictModel):
    outcome: Outcome
    targets: list[Target]
    gaps: list[Gap]
    citations: list[Citation]


class FinancialAnswer(EvidenceResult):
    kind: Literal["financial"] = "financial"
    facts: list[FinancialValue]
    calculations: list[FinancialValue]


class QualitativeAnswer(EvidenceResult):
    kind: Literal["qualitative"] = "qualitative"
    index_version: int
    excerpts: list[Excerpt]


class Clarification(StrictModel):
    kind: Literal["clarification"] = "clarification"
    code: ClarificationCode
    message: str


ResearchAnswer = Annotated[
    FinancialAnswer | QualitativeAnswer | Clarification, Field(discriminator="kind")
]


class ComparisonCell(StrictModel):
    target_id: int
    value: FinancialValue | None
    gap_target_id: int | None


class ChartSeries(StrictModel):
    ticker: Ticker
    metric: NumericalMetric
    unit: Literal["USD", "percent"]
    points: list[ComparisonCell]


class ReportSection(StrictModel):
    title: Literal[
        "Executive summary",
        "Financial comparison",
        "Growth and profitability",
        "Multi-year trends",
        "Filing evidence",
        "Business performance",
        "Business risks",
        "Comparative findings",
    ]
    target_ids: list[int]


class ReportFinding(StrictModel):
    section: Literal[
        "Executive summary",
        "Growth and profitability",
        "Multi-year trends",
        "Business performance",
        "Business risks",
        "Comparative findings",
    ]
    text: str
    target_ids: list[int]
    citation_ids: list[UUID]


class ReportContent(StrictModel):
    schema_version: Literal[1] = 1
    title: str
    sections: list[ReportSection]
    targets: list[Target]
    facts: list[FinancialValue]
    calculations: list[FinancialValue]
    comparison: list[ComparisonCell]
    chart_series: list[ChartSeries]
    excerpts: list[Excerpt]
    gaps: list[Gap]
    findings: list[ReportFinding] = Field(default_factory=list)


class ResearchRunResponse(StrictModel):
    run_id: UUID
    workspace_id: UUID
    report_id: UUID
    status: Literal["completed"] = "completed"
    outcome: Outcome
    created_at: datetime
    completed_at: datetime


class ResearchReport(ResearchRunResponse):
    report_created_at: datetime
    report: ReportContent
    citations: list[Citation]


class AcceptedRun(StrictModel):
    run_id: UUID
    workspace_id: UUID
    status: Literal["queued"] = "queued"
    created_at: datetime


class ActiveRun(AcceptedRun):
    status: Literal["queued", "running"]
    attempts: int


class RunError(StrictModel):
    code: str


class FailedRun(AcceptedRun):
    status: Literal["failed"] = "failed"
    finished_at: datetime
    error: RunError


RunStatus = Annotated[
    ActiveRun | FailedRun | ResearchRunResponse, Field(discriminator="status")
]


class RunHistory(StrictModel):
    items: list[RunStatus]
    has_more: bool


class ResearchProgress(StrictModel):
    stage: Literal["planning", "retrieving", "verifying", "saving"]
    generation: StrictInt = Field(ge=1)
