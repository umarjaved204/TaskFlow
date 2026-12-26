"""cancelling

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

STATUSES = "'pending', 'queued', 'running', 'retrying', 'completed', 'failed'"
OUTCOMES = "'completed', 'failed', 'released'"


def _allow(statuses: str, outcomes: str) -> None:
    op.create_check_constraint(op.f("ck_jobs_status"), "jobs", f"status IN ({statuses})")
    op.create_check_constraint(
        op.f("ck_job_attempts_outcome"), "job_attempts", f"outcome IN ({outcomes})"
    )


def upgrade() -> None:
    op.add_column("jobs", sa.Column("cancel_requested_at", sa.DateTime(timezone=True)))
    op.drop_constraint("ck_jobs_status", "jobs")
    op.drop_constraint("ck_job_attempts_outcome", "job_attempts")
    _allow(f"{STATUSES}, 'cancelled'", f"{OUTCOMES}, 'cancelled'")


def downgrade() -> None:
    op.drop_constraint("ck_jobs_status", "jobs")
    op.drop_constraint("ck_job_attempts_outcome", "job_attempts")
    op.execute(
        "UPDATE jobs SET status = 'failed', failure_reason = 'non_retryable'"
        " WHERE status = 'cancelled'"
    )
    op.execute("UPDATE job_attempts SET outcome = 'failed' WHERE outcome = 'cancelled'")
    _allow(STATUSES, OUTCOMES)
    op.drop_column("jobs", "cancel_requested_at")
