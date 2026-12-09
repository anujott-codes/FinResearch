from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RefreshSession(Base):
    __tablename__ = "refresh_sessions"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_refresh_sessions_token"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[UUID] = mapped_column(index=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (
        UniqueConstraint("ticker", name="uq_companies_ticker"),
        UniqueConstraint("cik", name="uq_companies_cik"),
        CheckConstraint(
            "ticker = upper(btrim(ticker)) AND ticker <> ''", name="ck_companies_ticker"
        ),
        CheckConstraint("cik ~ '^[0-9]{10}$'", name="ck_companies_cik"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ticker: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(120))
    cik: Mapped[str] = mapped_column(String(10))


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint("index_version >= 0", name="ck_workspaces_index_version"),
        CheckConstraint(
            "status IN ('pending','processing','ready','partial','failed')",
            name="ck_workspaces_status",
        ),
        Index("ix_workspaces_owner_created_id", "owner_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24), server_default="pending")
    index_version: Mapped[int] = mapped_column(server_default="0")
    vector_config: Mapped[str | None] = mapped_column(String(120))
    vector_collection_id: Mapped[UUID | None]
    deletion_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class WorkspaceCompany(Base):
    __tablename__ = "workspace_companies"
    __table_args__ = (
        CheckConstraint(
            "fiscal_year BETWEEN 2022 AND 2024",
            name="ck_workspace_companies_fiscal_year",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True
    )
    fiscal_year: Mapped[int] = mapped_column(primary_key=True)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("storage_key", name="uq_documents_storage_key"),
        UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id"),
        CheckConstraint(
            "ingestion_status IN ('not_requested','queued','processing','indexed','failed') "
            "AND ((ingestion_status = 'indexed') = (published_config IS NOT NULL))",
            name="ck_documents_ingestion_status",
        ),
        CheckConstraint(
            "document_type <> 'sec_10k' OR (company_id IS NOT NULL AND fiscal_year IS NOT NULL "
            "AND fiscal_year BETWEEN 2022 AND 2024 AND source_url IS NOT NULL "
            "AND accession_number IS NOT NULL AND filing_form IS NOT NULL AND filing_form = '10-K' "
            "AND report_date IS NOT NULL AND filed_date IS NOT NULL AND filed_date > report_date "
            "AND content_type IS NOT NULL AND content_type = 'text/html' "
            "AND status IN ('uploading','stored'))",
            name="ck_documents_sec_filing",
        ),
        Index(
            "uq_documents_sec_accession",
            "workspace_id",
            "company_id",
            "accession_number",
            unique=True,
            postgresql_where=text("document_type = 'sec_10k'"),
        ),
        CheckConstraint("size_bytes > 0", name="ck_documents_size"),
        CheckConstraint("file_hash ~ '^[0-9a-f]{64}$'", name="ck_documents_sha256"),
        CheckConstraint(
            "document_type <> 'uploaded_pdf' OR (filename IS NOT NULL "
            "AND content_type IS NOT NULL AND content_type = 'application/pdf' "
            "AND company_id IS NULL AND fiscal_year IS NULL)",
            name="ck_documents_uploaded_pdf",
        ),
        Index(
            "ix_documents_workspace_status_created_id",
            "workspace_id",
            "status",
            "created_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    company_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT")
    )
    fiscal_year: Mapped[int | None]
    document_type: Mapped[str] = mapped_column(String(24))
    source_url: Mapped[str | None]
    accession_number: Mapped[str | None] = mapped_column(String(32))
    filing_form: Mapped[str | None] = mapped_column(String(10))
    report_date: Mapped[date | None]
    filed_date: Mapped[date | None]
    ingestion_status: Mapped[str] = mapped_column(
        String(24), server_default="not_requested"
    )
    published_config: Mapped[str | None] = mapped_column(String(64))
    filename: Mapped[str | None] = mapped_column(String(255))
    content_type: Mapped[str | None] = mapped_column(String(127))
    size_bytes: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(255))
    file_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    deletion_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'sec' AND company_id IS NOT NULL AND fiscal_year IS NOT NULL "
            "AND fiscal_year BETWEEN 2022 AND 2024 AND pdf_id IS NULL) OR "
            "(kind = 'pdf' AND company_id IS NULL AND fiscal_year IS NULL "
            "AND pdf_id IS NOT NULL AND document_id IS NOT NULL AND document_id = pdf_id)",
            name="ck_ingestion_jobs_target",
        ),
        CheckConstraint(
            "status IN ('queued','processing','succeeded','failed') AND attempts >= 0 "
            "AND generation > 0 AND ((status = 'processing') = (attempt_token IS NOT NULL)) "
            "AND ((status = 'processing') = (lease_until IS NOT NULL))",
            name="ck_ingestion_jobs_state",
        ),
        ForeignKeyConstraint(
            ("workspace_id", "document_id"),
            ("documents.workspace_id", "documents.id"),
            name="fk_ingestion_jobs_document",
            ondelete="CASCADE",
        ),
        Index(
            "uq_ingestion_jobs_sec",
            "workspace_id",
            "company_id",
            "fiscal_year",
            unique=True,
            postgresql_where=text("kind = 'sec'"),
        ),
        Index(
            "uq_ingestion_jobs_pdf",
            "workspace_id",
            "pdf_id",
            unique=True,
            postgresql_where=text("kind = 'pdf'"),
        ),
        Index("ix_ingestion_jobs_workspace_status", "workspace_id", "status"),
        Index(
            "ix_ingestion_jobs_due",
            "next_attempt_at",
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "ix_ingestion_jobs_expired",
            "lease_until",
            postgresql_where=text("status = 'processing'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(8))
    company_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT")
    )
    fiscal_year: Mapped[int | None]
    pdf_id: Mapped[UUID | None]
    document_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(String(12), server_default="queued")
    generation: Mapped[int] = mapped_column(server_default="1")
    attempts: Mapped[int] = mapped_column(server_default="0")
    attempt_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    error_code: Mapped[str | None] = mapped_column(String(48))
    coverage: Mapped[dict] = mapped_column(JSONB, server_default="{}")


class FinancialFact(Base):
    __tablename__ = "financial_facts"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "metric",
            "taxonomy",
            "concept",
            "unit",
            "period_start",
            "period_end",
            "accession_number",
            "value",
            name="uq_financial_facts_observation",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "unit = 'USD' AND fiscal_year BETWEEN 2022 AND 2024 AND form IN ('10-K','10-K/A') "
            "AND filed_date > period_end AND (period_start IS NULL OR period_start < period_end)",
            name="ck_financial_facts_period",
        ),
        Index(
            "ix_financial_facts_lookup",
            "company_id",
            "metric",
            "fiscal_year",
            "filed_date",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT")
    )
    metric: Mapped[str] = mapped_column(String(24))
    taxonomy: Mapped[str] = mapped_column(String(24))
    concept: Mapped[str] = mapped_column(String(128))
    value: Mapped[Decimal] = mapped_column(Numeric)
    unit: Mapped[str] = mapped_column(String(12))
    fiscal_year: Mapped[int]
    period_start: Mapped[date | None]
    period_end: Mapped[date]
    form: Mapped[str] = mapped_column(String(10))
    accession_number: Mapped[str] = mapped_column(String(32))
    filed_date: Mapped[date]
    provenance: Mapped[dict] = mapped_column(JSONB)


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "configuration",
            "position",
            name="uq_document_chunks_position",
        ),
        CheckConstraint(
            "position >= 0 AND content <> ''", name="ck_document_chunks_content"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE")
    )
    position: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    configuration: Mapped[str] = mapped_column(String(64))
    parser_version: Mapped[str] = mapped_column(String(64))
    chunker_version: Mapped[str] = mapped_column(String(24))
    section: Mapped[str | None] = mapped_column(Text)
    locator: Mapped[dict] = mapped_column(JSONB)


class FinancialRevision(Base):
    __tablename__ = "financial_revision"
    __table_args__ = (
        CheckConstraint("id = 1 AND revision >= 0", name="ck_financial_revision"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    revision: Mapped[int]


class ResearchRun(Base):
    __tablename__ = "research_runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_research_runs_workspace_id"),
        CheckConstraint(
            "status IN ('queued','running','completed','failed')",
            name="ck_research_runs_status",
        ),
        CheckConstraint(
            "(status = 'completed' AND outcome IS NOT NULL AND completed_at IS NOT NULL "
            "AND outcome IN ('complete','partial','insufficient_evidence')) OR "
            "(status <> 'completed' AND outcome IS NULL AND completed_at IS NULL)",
            name="ck_research_runs_outcome",
        ),
        CheckConstraint(
            "attempts >= 0 AND generation >= 0 AND "
            "(status = 'running') = (lease_until IS NOT NULL) AND "
            "(status = 'failed') = (error_code IS NOT NULL) AND "
            "(status IN ('completed','failed')) = (finished_at IS NOT NULL) AND "
            "(status = 'queued') = (next_attempt_at IS NOT NULL)",
            name="ck_research_runs_lifecycle",
        ),
        Index(
            "uq_research_runs_key", "workspace_id", "idempotency_digest", unique=True
        ),
        Index(
            "ix_research_runs_due",
            "next_attempt_at",
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "ix_research_runs_lease",
            "lease_until",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    query: Mapped[str] = mapped_column(String(1000))
    authorized_pairs: Mapped[list] = mapped_column(JSONB)
    admitted_pairs: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    request_envelope: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    request_digest: Mapped[str | None] = mapped_column(String(64))
    idempotency_digest: Mapped[str | None] = mapped_column(String(64))
    admission_request_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str | None] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(server_default="0")
    generation: Mapped[int] = mapped_column(server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "conversations"

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )


class ChatTurn(Base):
    __tablename__ = "chat_turns"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "client_message_id", name="uq_chat_client_message"
        ),
        ForeignKeyConstraint(
            ("workspace_id", "research_run_id"),
            ("research_runs.workspace_id", "research_runs.id"),
            ondelete="CASCADE",
        ),
        UniqueConstraint("research_run_id", name="uq_chat_research_run"),
        CheckConstraint(
            "num_nonnulls(processing_until, assistant, research_run_id) = 1",
            name="ck_chat_turn_state",
        ),
        Index("ix_chat_workspace_history", "workspace_id", "created_at", "id"),
        Index(
            "uq_chat_workspace_processing",
            "workspace_id",
            unique=True,
            postgresql_where=text("processing_until IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.workspace_id", ondelete="CASCADE")
    )
    client_message_id: Mapped[UUID]
    message: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    processing_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assistant: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    context: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    research_run_id: Mapped[UUID | None]


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("research_run_id", name="uq_reports_run"),
        CheckConstraint("schema_version > 0", name="ck_reports_schema_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    research_run_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_runs.id", ondelete="CASCADE")
    )
    schema_version: Mapped[int]
    structured_content: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ReportCitation(Base):
    __tablename__ = "citations"
    __table_args__ = (
        UniqueConstraint(
            "report_id", "financial_fact_id", name="uq_citations_report_fact"
        ),
        UniqueConstraint("report_id", "chunk_id", name="uq_citations_report_chunk"),
        CheckConstraint(
            "(evidence_type = 'fact' AND financial_fact_id IS NOT NULL AND chunk_id IS NULL) "
            "OR (evidence_type = 'chunk' AND financial_fact_id IS NULL)",
            name="ck_citations_source",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), index=True
    )
    evidence_type: Mapped[str] = mapped_column(String(8))
    financial_fact_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("financial_facts.id", ondelete="RESTRICT")
    )
    chunk_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("document_chunks.id", ondelete="SET NULL")
    )
    source_snapshot: Mapped[dict] = mapped_column(JSONB)
