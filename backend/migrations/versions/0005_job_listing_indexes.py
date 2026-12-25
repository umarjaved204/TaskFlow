"""job listing indexes

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_jobs_application_id_id", "jobs", ["application_id", "id"])
    op.create_index("ix_jobs_queue_id_id", "jobs", ["queue_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_queue_id_id", "jobs")
    op.drop_index("ix_jobs_application_id_id", "jobs")
