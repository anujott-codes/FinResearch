"""Create workspaces, company selections and document metadata."""

from uuid import UUID

import sqlalchemy as sa

from alembic import op

revision = "0003_workspaces_documents"
down_revision = "0002_refresh_sessions"
branch_labels = None
depends_on = None


def timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    companies = op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("ticker", sa.String(10), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("cik", sa.String(10), nullable=False),
        sa.UniqueConstraint("ticker", name="uq_companies_ticker"),
        sa.UniqueConstraint("cik", name="uq_companies_cik"),
        sa.CheckConstraint(
            "ticker = upper(btrim(ticker)) AND ticker <> ''", name="ck_companies_ticker"
        ),
        sa.CheckConstraint("cik ~ '^[0-9]{10}$'", name="ck_companies_cik"),
    )
    op.bulk_insert(
        companies,
        [
            {
                "id": UUID("00a3bdf451e9416da4764331a4358ebb"),
                "ticker": "AAPL",
                "name": "Apple Inc.",
                "cik": "0000320193",
            },
            {
                "id": UUID("895386cb10164aa98eb4ab0cba46904d"),
                "ticker": "MSFT",
                "name": "Microsoft Corporation",
                "cik": "0000789019",
            },
        ],
        multiinsert=False,
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), server_default="pending", nullable=False),
        sa.Column("index_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("deletion_started_at", sa.DateTime(timezone=True)),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.CheckConstraint("index_version >= 0", name="ck_workspaces_index_version"),
    )
    op.create_index(
        "ix_workspaces_owner_created_id", "workspaces", ["owner_id", "created_at", "id"]
    )
    op.create_table(
        "workspace_companies",
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("companies.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("fiscal_year", sa.Integer(), primary_key=True),
        sa.CheckConstraint(
            "fiscal_year BETWEEN 2022 AND 2024",
            name="ck_workspace_companies_fiscal_year",
        ),
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="RESTRICT")
        ),
        sa.Column("fiscal_year", sa.Integer()),
        sa.Column("document_type", sa.String(24), nullable=False),
        sa.Column("source_url", sa.String()),
        sa.Column("accession_number", sa.String(32)),
        sa.Column("filename", sa.String(255)),
        sa.Column("content_type", sa.String(127)),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(255), nullable=False),
        sa.Column("file_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.UniqueConstraint("storage_key", name="uq_documents_storage_key"),
        sa.CheckConstraint("size_bytes > 0", name="ck_documents_size"),
        sa.CheckConstraint("file_hash ~ '^[0-9a-f]{64}$'", name="ck_documents_sha256"),
        sa.CheckConstraint(
            "document_type <> 'uploaded_pdf' OR (filename IS NOT NULL "
            "AND content_type IS NOT NULL AND content_type = 'application/pdf' "
            "AND company_id IS NULL AND fiscal_year IS NULL)",
            name="ck_documents_uploaded_pdf",
        ),
    )
    op.create_index(
        "ix_documents_workspace_status_created_id",
        "documents",
        ["workspace_id", "status", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_table("documents")
    op.drop_table("workspace_companies")
    op.drop_table("workspaces")
    op.drop_table("companies")
