"""jobs

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The target of the composite foreign key below.
    op.create_unique_constraint("uq_queues_id_application_id", "queues", ["id", "application_id"])
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("queue_id", sa.Uuid(), nullable=False),
        sa.Column("task", sa.String(200), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column(
            "ready_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        # Both columns together, so a job cannot use another application's queue.
        sa.ForeignKeyConstraint(
            ["queue_id", "application_id"],
            ["queues.id", "queues.application_id"],
            name="fk_jobs_queue_id_application_id",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'queued', 'running', 'completed', 'failed')",
            name=op.f("ck_jobs_status"),
        ),
    )


def downgrade() -> None:
    op.drop_table("jobs")
    op.drop_constraint("uq_queues_id_application_id", "queues")
