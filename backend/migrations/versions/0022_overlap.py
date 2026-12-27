"""overlap

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The default is for existing rows only. The application sets this on new ones.
    op.add_column(
        "schedules", sa.Column("overlap", sa.String(20), server_default="skip", nullable=False)
    )
    op.alter_column("schedules", "overlap", server_default=None)
    op.create_check_constraint(
        op.f("ck_schedules_overlap"), "schedules", "overlap IN ('skip', 'allow')"
    )
    op.create_index(
        "ix_jobs_schedule_unfinished",
        "jobs",
        ["schedule_id"],
        postgresql_where=sa.text(
            "schedule_id IS NOT NULL"
            " AND status IN ('scheduled', 'pending', 'queued', 'running', 'retrying')"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_schedule_unfinished", "jobs")
    op.drop_constraint("ck_schedules_overlap", "schedules")
    op.drop_column("schedules", "overlap")
