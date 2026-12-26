"""retries

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The defaults are for existing rows only. The application sets these on new ones.
    for table, name, kind, default in (
        ("queues", "max_retries", sa.Integer(), "5"),
        ("queues", "retry_initial_delay_seconds", sa.Integer(), "5"),
        ("queues", "retry_multiplier", sa.Float(), "2"),
        ("queues", "retry_max_delay_seconds", sa.Integer(), "900"),
        ("jobs", "max_retries", sa.Integer(), "5"),
    ):
        op.add_column(table, sa.Column(name, kind, server_default=default, nullable=False))
        op.alter_column(table, name, server_default=None)
    op.add_column(
        "jobs", sa.Column("failure_count", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("jobs", sa.Column("failure_reason", sa.String(20)))
    op.create_check_constraint(
        op.f("ck_jobs_failure_reason"),
        "jobs",
        "failure_reason IN ('retries_exhausted', 'non_retryable')",
    )
    op.add_column("job_attempts", sa.Column("outcome", sa.String(20)))
    op.create_check_constraint(
        op.f("ck_job_attempts_outcome"), "job_attempts", "outcome IN ('completed', 'failed')"
    )
    op.add_column("job_attempts", sa.Column("retry_delay_seconds", sa.Float()))

    op.drop_constraint("ck_jobs_status", "jobs")
    op.create_check_constraint(
        op.f("ck_jobs_status"),
        "jobs",
        "status IN ('pending', 'queued', 'running', 'retrying', 'completed', 'failed')",
    )
    op.create_index(
        "ix_jobs_retrying", "jobs", ["ready_at"], postgresql_where=sa.text("status = 'retrying'")
    )

    # Until now, a job's first failure was final.
    op.execute(
        "UPDATE job_attempts"
        " SET outcome = CASE WHEN error_type IS NULL THEN 'completed' ELSE 'failed' END"
        " WHERE finished_at IS NOT NULL"
    )
    op.execute(
        "UPDATE jobs SET max_retries = 0, failure_count = 1, failure_reason = CASE WHEN EXISTS ("
        " SELECT FROM job_attempts a WHERE a.job_id = jobs.id AND a.attempt = jobs.attempt"
        " AND a.error_type IN ('invalid_result', 'result_too_large')"
        ") THEN 'non_retryable' ELSE 'retries_exhausted' END"
        " WHERE status = 'failed'"
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_retrying", "jobs")
    op.execute("UPDATE jobs SET status = 'pending' WHERE status = 'retrying'")
    op.drop_constraint("ck_jobs_status", "jobs")
    op.create_check_constraint(
        op.f("ck_jobs_status"),
        "jobs",
        "status IN ('pending', 'queued', 'running', 'completed', 'failed')",
    )
    op.drop_column("job_attempts", "retry_delay_seconds")
    op.drop_column("job_attempts", "outcome")
    for name in ("failure_reason", "failure_count", "max_retries"):
        op.drop_column("jobs", name)
    for name in (
        "retry_max_delay_seconds",
        "retry_multiplier",
        "retry_initial_delay_seconds",
        "max_retries",
    ):
        op.drop_column("queues", name)
