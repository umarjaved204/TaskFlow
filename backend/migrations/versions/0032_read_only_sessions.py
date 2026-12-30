"""read-only sessions

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "admin_sessions",
        sa.Column("read_only", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    # Older code would take the session of a demo visitor for the admin's.
    op.execute("DELETE FROM admin_sessions WHERE read_only")
    op.drop_column("admin_sessions", "read_only")
