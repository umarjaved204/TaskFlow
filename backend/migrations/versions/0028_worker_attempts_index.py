"""worker attempts index

Revision ID: 0028
Revises: 0027
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_job_attempts_worker_id", "job_attempts", ["worker_id"])


def downgrade() -> None:
    op.drop_index("ix_job_attempts_worker_id", "job_attempts")
