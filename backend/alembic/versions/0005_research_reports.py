"""Add completed research runs, reports and evidence snapshots."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0005_research_reports"
down_revision = "0004_data_ingestion_facts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("query", sa.String(1000), nullable=False),
        sa.Column("authorized_pairs", postgresql.JSONB, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="completed"),
        sa.Column("outcome", sa.String(24), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "completed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("status = 'completed'", name="ck_research_runs_status"),
        sa.CheckConstraint(
            "outcome IN ('complete','partial','insufficient_evidence')",
            name="ck_research_runs_outcome",
        ),
    )
    op.create_index("ix_research_runs_workspace_id", "research_runs", ["workspace_id"])
    op.create_table(
        "reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "research_run_id",
            sa.Uuid(),
            sa.ForeignKey("research_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("schema_version", sa.Integer, nullable=False),
        sa.Column("structured_content", postgresql.JSONB, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("research_run_id", name="uq_reports_run"),
        sa.CheckConstraint("schema_version > 0", name="ck_reports_schema_version"),
    )
    op.create_table(
        "citations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "report_id",
            sa.Uuid(),
            sa.ForeignKey("reports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("evidence_type", sa.String(8), nullable=False),
        sa.Column(
            "financial_fact_id",
            sa.Uuid(),
            sa.ForeignKey("financial_facts.id", ondelete="RESTRICT"),
        ),
        sa.Column(
            "chunk_id",
            sa.Uuid(),
            sa.ForeignKey("document_chunks.id", ondelete="SET NULL"),
        ),
        sa.Column("source_snapshot", postgresql.JSONB, nullable=False),
        sa.UniqueConstraint(
            "report_id", "financial_fact_id", name="uq_citations_report_fact"
        ),
        sa.UniqueConstraint("report_id", "chunk_id", name="uq_citations_report_chunk"),
        sa.CheckConstraint(
            "(evidence_type = 'fact' AND financial_fact_id IS NOT NULL AND chunk_id IS NULL) "
            "OR (evidence_type = 'chunk' AND financial_fact_id IS NULL)",
            name="ck_citations_source",
        ),
    )
    op.create_index("ix_citations_report_id", "citations", ["report_id"])


def downgrade() -> None:
    op.drop_table("citations")
    op.drop_table("reports")
    op.drop_table("research_runs")
