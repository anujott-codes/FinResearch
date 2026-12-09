"""Track incomplete private PDF deletion."""

import sqlalchemy as sa

from alembic import op

revision = "0007_document_deletion"
down_revision = "0006_research_reliability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("deletion_started_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documents", "deletion_started_at")
