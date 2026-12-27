"""jobs from schedules

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("schedule_id", sa.Uuid()))
    op.add_column("jobs", sa.Column("scheduled_for", sa.DateTime(timezone=True)))
    op.create_foreign_key(
        "fk_jobs_schedule_id", "jobs", "schedules", ["schedule_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index(
        "ix_jobs_schedule_run",
        "jobs",
        ["schedule_id", "scheduled_for"],
        unique=True,
        postgresql_where=sa.text("schedule_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_schedule_run", "jobs")
    op.drop_constraint("fk_jobs_schedule_id", "jobs")
    op.drop_column("jobs", "scheduled_for")
    op.drop_column("jobs", "schedule_id")
