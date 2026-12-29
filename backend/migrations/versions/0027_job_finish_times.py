"""job finish times

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("finished_at", sa.DateTime(timezone=True)))
    # The end of the latest attempt. A job can also be cancelled between attempts or before the
    # first, and then the request ended it. Without either, the job counts as finished now: it is
    # better kept for too long than deleted too early.
    op.execute(
        "UPDATE jobs SET finished_at = coalesce(greatest("
        " (SELECT a.finished_at FROM job_attempts a"
        " WHERE a.job_id = jobs.id AND a.attempt = jobs.attempt),"
        " CASE WHEN status = 'cancelled' THEN cancel_requested_at END"
        "), now())"
        " WHERE status IN ('completed', 'failed', 'cancelled')"
    )
    op.create_check_constraint(
        op.f("ck_jobs_finished_at"),
        "jobs",
        "(finished_at IS NOT NULL) = (status IN ('completed', 'failed', 'cancelled'))",
    )
    op.create_index(
        "ix_jobs_finished_at",
        "jobs",
        ["finished_at"],
        postgresql_where=sa.text("finished_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_finished_at", "jobs")
    op.drop_constraint("ck_jobs_finished_at", "jobs")
    op.drop_column("jobs", "finished_at")
