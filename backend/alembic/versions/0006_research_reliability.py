"""Allow queued research and add the financial cache revision."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0006_research_reliability"
down_revision = "0005_research_reports"
branch_labels = None
depends_on = None

RUNS = "research_runs"
DATES = ("finished_at", "started_at", "next_attempt_at", "published_at", "lease_until")
STRINGS = ("request_digest", "idempotency_digest", "error_code")
JSON_FIELDS = ("admitted_pairs", "request_envelope")
COUNTERS = ("attempts", "generation")


def upgrade() -> None:
    op.drop_constraint("ck_research_runs_status", RUNS, type_="check")
    op.drop_constraint("ck_research_runs_outcome", RUNS, type_="check")
    op.alter_column(RUNS, "status", server_default=None)
    op.alter_column(RUNS, "completed_at", nullable=True, server_default=None)
    op.alter_column(RUNS, "outcome", nullable=True)
    for field in DATES:
        op.add_column(RUNS, sa.Column(field, sa.DateTime(timezone=True)))
    for field in STRINGS:
        op.add_column(RUNS, sa.Column(field, sa.String(64)))
    for field in JSON_FIELDS:
        op.add_column(RUNS, sa.Column(field, JSONB()))
    for field in COUNTERS:
        op.add_column(
            RUNS, sa.Column(field, sa.Integer(), nullable=False, server_default="0")
        )
    op.add_column(RUNS, sa.Column("admission_request_id", sa.Uuid()))
    op.execute("UPDATE research_runs SET finished_at = completed_at")
    op.create_check_constraint(
        "ck_research_runs_status",
        RUNS,
        "status IN ('queued','running','completed','failed')",
    )
    op.create_check_constraint(
        "ck_research_runs_outcome",
        RUNS,
        "(status = 'completed' AND outcome IS NOT NULL AND completed_at IS NOT NULL "
        "AND outcome IN ('complete','partial','insufficient_evidence')) OR "
        "(status <> 'completed' AND outcome IS NULL AND completed_at IS NULL)",
    )
    op.create_check_constraint(
        "ck_research_runs_lifecycle",
        RUNS,
        "attempts >= 0 AND generation >= 0 AND "
        "(status = 'running') = (lease_until IS NOT NULL) AND "
        "(status = 'failed') = (error_code IS NOT NULL) AND "
        "(status IN ('completed','failed')) = (finished_at IS NOT NULL) AND "
        "(status = 'queued') = (next_attempt_at IS NOT NULL)",
    )
    op.create_index(
        "uq_research_runs_key",
        RUNS,
        ["workspace_id", "idempotency_digest"],
        unique=True,
    )
    op.create_index(
        "ix_research_runs_due",
        RUNS,
        ["next_attempt_at"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "ix_research_runs_lease",
        RUNS,
        ["lease_until"],
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "financial_revision",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1 AND revision >= 0", name="ck_financial_revision"),
    )
    op.execute("INSERT INTO financial_revision (id, revision) VALUES (1, 0)")


def downgrade() -> None:
    op.execute("DELETE FROM research_runs WHERE status <> 'completed'")
    op.drop_table("financial_revision")
    for name in (
        "ix_research_runs_lease",
        "ix_research_runs_due",
        "uq_research_runs_key",
    ):
        op.drop_index(name, table_name=RUNS)
    for constraint in ("lifecycle", "outcome", "status"):
        op.drop_constraint(f"ck_research_runs_{constraint}", RUNS, type_="check")
    for field in (*DATES, *STRINGS, *JSON_FIELDS, *COUNTERS, "admission_request_id"):
        op.drop_column(RUNS, field)
    op.alter_column(RUNS, "outcome", nullable=False)
    op.alter_column(RUNS, "completed_at", nullable=False, server_default=sa.func.now())
    op.alter_column(RUNS, "status", server_default="completed")
    op.create_check_constraint("ck_research_runs_status", RUNS, "status = 'completed'")
    op.create_check_constraint(
        "ck_research_runs_outcome",
        RUNS,
        "outcome IN ('complete','partial','insufficient_evidence')",
    )
