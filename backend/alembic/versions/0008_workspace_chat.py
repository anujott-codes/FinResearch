"""Persist one research conversation per workspace."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0008_workspace_chat"
down_revision = "0007_document_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_research_runs_workspace_id", "research_runs", ["workspace_id", "id"]
    )
    op.create_table(
        "conversations",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
    )
    op.create_table(
        "chat_turns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("client_message_id", sa.Uuid(), nullable=False),
        sa.Column("message", sa.String(1000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processing_until", sa.DateTime(timezone=True)),
        sa.Column("assistant", JSONB(none_as_null=True)),
        sa.Column("context", JSONB(none_as_null=True)),
        sa.Column("research_run_id", sa.Uuid()),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["conversations.workspace_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_run_id"],
            ["research_runs.workspace_id", "research_runs.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "workspace_id", "client_message_id", name="uq_chat_client_message"
        ),
        sa.UniqueConstraint("research_run_id", name="uq_chat_research_run"),
        sa.CheckConstraint(
            "num_nonnulls(processing_until, assistant, research_run_id) = 1",
            name="ck_chat_turn_state",
        ),
    )
    op.create_index(
        "ix_chat_workspace_history", "chat_turns", ["workspace_id", "created_at", "id"]
    )
    op.create_index(
        "uq_chat_workspace_processing",
        "chat_turns",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("processing_until IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("chat_turns")
    op.drop_table("conversations")
    op.drop_constraint("uq_research_runs_workspace_id", "research_runs", type_="unique")
