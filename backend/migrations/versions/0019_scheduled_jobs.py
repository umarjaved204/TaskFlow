"""scheduled jobs

Revision ID: 0019
Revises: 0018
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

STATUSES = "'pending', 'queued', 'running', 'retrying', 'completed', 'failed', 'cancelled'"


def upgrade() -> None:
    op.drop_constraint("ck_jobs_status", "jobs")
    op.create_check_constraint(
        op.f("ck_jobs_status"), "jobs", f"status IN ({STATUSES}, 'scheduled')"
    )
    op.drop_index("ix_jobs_retrying", "jobs")
    op.create_index(
        "ix_jobs_waiting",
        "jobs",
        ["ready_at"],
        postgresql_where=sa.text("status IN ('scheduled', 'retrying')"),
    )


def downgrade() -> None:
    # Older versions hold these until ready_at too, so the jobs still wait for their time.
    op.execute("UPDATE jobs SET status = 'retrying' WHERE status = 'scheduled'")
    op.drop_index("ix_jobs_waiting", "jobs")
    op.create_index(
        "ix_jobs_retrying", "jobs", ["ready_at"], postgresql_where=sa.text("status = 'retrying'")
    )
    op.drop_constraint("ck_jobs_status", "jobs")
    op.create_check_constraint(op.f("ck_jobs_status"), "jobs", f"status IN ({STATUSES})")
