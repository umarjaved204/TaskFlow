"""results

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("result", JSONB()))
    op.add_column("job_attempts", sa.Column("finished_at", sa.DateTime(timezone=True)))
    op.add_column("job_attempts", sa.Column("error_type", sa.String(200)))
    op.add_column("job_attempts", sa.Column("error_message", sa.String(2000)))


def downgrade() -> None:
    op.drop_column("job_attempts", "error_message")
    op.drop_column("job_attempts", "error_type")
    op.drop_column("job_attempts", "finished_at")
    op.drop_column("jobs", "result")
