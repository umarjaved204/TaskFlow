"""worker status

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Older workers never said how many slots they had. They count as last seen when they started,
    # so they show as dead, not as active for the first 30 s.
    op.add_column("workers", sa.Column("slots", sa.Integer(), server_default="0", nullable=False))
    op.alter_column("workers", "slots", server_default=None)
    op.add_column(
        "workers",
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.execute("UPDATE workers SET last_seen_at = started_at")
    op.add_column("workers", sa.Column("stopping_at", sa.DateTime(timezone=True)))
    op.add_column("workers", sa.Column("stopped_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("workers", "stopped_at")
    op.drop_column("workers", "stopping_at")
    op.drop_column("workers", "last_seen_at")
    op.drop_column("workers", "slots")
