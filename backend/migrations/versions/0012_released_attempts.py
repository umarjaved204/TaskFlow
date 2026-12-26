"""released attempts

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_job_attempts_outcome", "job_attempts")
    op.create_check_constraint(
        op.f("ck_job_attempts_outcome"),
        "job_attempts",
        "outcome IN ('completed', 'failed', 'released')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_job_attempts_outcome", "job_attempts")
    op.execute("UPDATE job_attempts SET outcome = 'failed' WHERE outcome = 'released'")
    op.create_check_constraint(
        op.f("ck_job_attempts_outcome"), "job_attempts", "outcome IN ('completed', 'failed')"
    )
