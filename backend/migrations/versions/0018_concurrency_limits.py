"""concurrency limits

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("queues", sa.Column("concurrency_limit", sa.Integer()))
    op.create_index(
        "ix_jobs_active",
        "jobs",
        ["queue_id"],
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_active", "jobs")
    op.drop_column("queues", "concurrency_limit")
