"""Add durable ingestion, exact facts, and canonical chunks."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0004_data_ingestion_facts"
down_revision = "0003_workspaces_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces", sa.Column("vector_collection_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "workspaces", sa.Column("vector_config", sa.String(length=120), nullable=True)
    )
    op.add_column(
        "documents", sa.Column("filing_form", sa.String(length=10), nullable=True)
    )
    op.add_column("documents", sa.Column("report_date", sa.Date(), nullable=True))
    op.add_column("documents", sa.Column("filed_date", sa.Date(), nullable=True))
    op.add_column(
        "documents",
        sa.Column(
            "ingestion_status",
            sa.String(length=24),
            server_default="not_requested",
            nullable=False,
        ),
    )
    op.add_column(
        "documents", sa.Column("published_config", sa.String(length=64), nullable=True)
    )
    op.create_check_constraint(
        "ck_workspaces_status",
        "workspaces",
        "status IN ('pending','processing','ready','partial','failed')",
    )
    op.create_unique_constraint(
        "uq_documents_workspace_id", "documents", ["workspace_id", "id"]
    )
    op.create_check_constraint(
        "ck_documents_ingestion_status",
        "documents",
        "ingestion_status IN ('not_requested','queued','processing','indexed','failed') AND ((ingestion_status = 'indexed') = (published_config IS NOT NULL))",
    )
    op.create_check_constraint(
        "ck_documents_sec_filing",
        "documents",
        "document_type <> 'sec_10k' OR (company_id IS NOT NULL AND fiscal_year IS NOT NULL AND fiscal_year BETWEEN 2022 AND 2024 AND source_url IS NOT NULL AND accession_number IS NOT NULL AND filing_form IS NOT NULL AND filing_form = '10-K' AND report_date IS NOT NULL AND filed_date IS NOT NULL AND filed_date > report_date AND content_type IS NOT NULL AND content_type = 'text/html' AND status IN ('uploading','stored'))",
    )
    op.create_index(
        "uq_documents_sec_accession",
        "documents",
        ["workspace_id", "company_id", "accession_number"],
        unique=True,
        postgresql_where=sa.text("document_type = 'sec_10k'"),
    )
    op.create_table(
        "financial_facts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("metric", sa.String(length=24), nullable=False),
        sa.Column("taxonomy", sa.String(length=24), nullable=False),
        sa.Column("concept", sa.String(length=128), nullable=False),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("unit", sa.String(length=12), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("form", sa.String(length=10), nullable=False),
        sa.Column("accession_number", sa.String(length=32), nullable=False),
        sa.Column("filed_date", sa.Date(), nullable=False),
        sa.Column(
            "provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.CheckConstraint(
            "unit = 'USD' AND fiscal_year BETWEEN 2022 AND 2024 AND form IN ('10-K','10-K/A') AND filed_date > period_end AND (period_start IS NULL OR period_start < period_end)",
            name="ck_financial_facts_period",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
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
    )
    op.create_index(
        "ix_financial_facts_lookup",
        "financial_facts",
        ["company_id", "metric", "fiscal_year", "filed_date"],
        unique=False,
    )
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("configuration", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=64), nullable=False),
        sa.Column("chunker_version", sa.String(length=24), nullable=False),
        sa.Column("section", sa.Text(), nullable=True),
        sa.Column("locator", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "position >= 0 AND content <> ''", name="ck_document_chunks_content"
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "document_id",
            "configuration",
            "position",
            name="uq_document_chunks_position",
        ),
    )
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("fiscal_year", sa.Integer(), nullable=True),
        sa.Column("pdf_id", sa.Uuid(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column(
            "status", sa.String(length=12), server_default="queued", nullable=False
        ),
        sa.Column("generation", sa.Integer(), server_default="1", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("attempt_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=48), nullable=True),
        sa.Column(
            "coverage",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.CheckConstraint(
            "(kind = 'sec' AND company_id IS NOT NULL AND fiscal_year IS NOT NULL AND fiscal_year BETWEEN 2022 AND 2024 AND pdf_id IS NULL) OR (kind = 'pdf' AND company_id IS NULL AND fiscal_year IS NULL AND pdf_id IS NOT NULL AND document_id IS NOT NULL AND document_id = pdf_id)",
            name="ck_ingestion_jobs_target",
        ),
        sa.CheckConstraint(
            "status IN ('queued','processing','succeeded','failed') AND attempts >= 0 AND generation > 0 AND ((status = 'processing') = (attempt_token IS NOT NULL)) AND ((status = 'processing') = (lease_until IS NOT NULL))",
            name="ck_ingestion_jobs_state",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_ingestion_jobs_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ingestion_jobs_due",
        "ingestion_jobs",
        ["next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "ix_ingestion_jobs_expired",
        "ingestion_jobs",
        ["lease_until"],
        unique=False,
        postgresql_where=sa.text("status = 'processing'"),
    )
    op.create_index(
        "ix_ingestion_jobs_workspace_status",
        "ingestion_jobs",
        ["workspace_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_ingestion_jobs_pdf",
        "ingestion_jobs",
        ["workspace_id", "pdf_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'pdf'"),
    )
    op.create_index(
        "uq_ingestion_jobs_sec",
        "ingestion_jobs",
        ["workspace_id", "company_id", "fiscal_year"],
        unique=True,
        postgresql_where=sa.text("kind = 'sec'"),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "vector_collection_id")
    op.drop_table("ingestion_jobs")
    op.drop_table("document_chunks")
    op.drop_table("financial_facts")
    op.execute("DELETE FROM documents WHERE document_type = 'sec_10k'")
    op.execute("UPDATE workspaces SET status = 'pending', index_version = 0")
    op.drop_index("uq_documents_sec_accession", table_name="documents")
    op.drop_constraint("ck_documents_sec_filing", "documents", type_="check")
    op.drop_constraint("ck_documents_ingestion_status", "documents", type_="check")
    op.drop_constraint("uq_documents_workspace_id", "documents", type_="unique")
    op.drop_constraint("ck_workspaces_status", "workspaces", type_="check")
    op.drop_column("workspaces", "vector_config")
    op.drop_column("documents", "published_config")
    op.drop_column("documents", "ingestion_status")
    op.drop_column("documents", "filed_date")
    op.drop_column("documents", "report_date")
    op.drop_column("documents", "filing_form")
