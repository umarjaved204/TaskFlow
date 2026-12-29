"""unfinished jobs by application

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def _create(*columns: str) -> None:
    op.create_index(
        "ix_jobs_unfinished",
        "jobs",
        columns,
        postgresql_where=sa.text(
            "status IN ('scheduled', 'pending', 'queued', 'running', 'retrying')"
        ),
    )


def upgrade() -> None:
    op.drop_index("ix_jobs_unfinished", "jobs")
    _create("status", "application_id")


def downgrade() -> None:
    op.drop_index("ix_jobs_unfinished", "jobs")
    _create("status")
