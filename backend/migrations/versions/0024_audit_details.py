"""audit details

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Both stay empty on older records.
    op.add_column("audit_log", sa.Column("application_id", sa.Uuid(), nullable=True))
    op.add_column("audit_log", sa.Column("settings", postgresql.JSONB(), nullable=True))
    op.create_foreign_key(
        op.f("fk_audit_log_application_id"),
        "audit_log",
        "applications",
        ["application_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_audit_log_application_id", "audit_log")
    op.drop_column("audit_log", "settings")
    op.drop_column("audit_log", "application_id")
