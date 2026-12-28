"""activity indexes

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_unfinished",
        "jobs",
        ["status"],
        postgresql_where=sa.text(
            "status IN ('scheduled', 'pending', 'queued', 'running', 'retrying')"
        ),
    )
    op.create_index("ix_job_attempts_finished_at", "job_attempts", ["finished_at"])


def downgrade() -> None:
    op.drop_index("ix_job_attempts_finished_at", "job_attempts")
    op.drop_index("ix_jobs_unfinished", "jobs")
