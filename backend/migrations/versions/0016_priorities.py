"""priorities

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("priority", sa.Integer(), server_default="0", nullable=False))
    # This rewrites the table, and locks it meanwhile.
    op.add_column(
        "jobs",
        sa.Column(
            "score",
            sa.Double(),
            sa.Computed(
                "(EXTRACT(epoch FROM (ready_at AT TIME ZONE 'UTC'))"
                " - (priority * 60)::numeric)::double precision",
                persisted=True,
            ),
            nullable=False,
        ),
    )
    op.drop_index("ix_jobs_pending", "jobs")
    op.create_index(
        "ix_jobs_pending",
        "jobs",
        ["queue_id", "score"],
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_pending", "jobs")
    op.create_index(
        "ix_jobs_pending", "jobs", ["ready_at"], postgresql_where=sa.text("status = 'pending'")
    )
    op.drop_column("jobs", "score")
    op.drop_column("jobs", "priority")
