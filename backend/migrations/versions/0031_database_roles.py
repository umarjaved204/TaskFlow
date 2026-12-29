"""database roles

Needs the roles from backend/roles.sql.

Revision ID: 0031
Revises: 0030
"""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

APP = (
    "applications, api_keys, queues, jobs, schedules, workers, job_attempts, audit_log,"
    " admin_sessions, login_throttle"
)
# What claiming, renewing, finishing and dispatching jobs takes. No deleting, and nothing at all on
# keys, sessions, sign-in counters, schedules or the audit log.
WORKER = {
    "applications": "SELECT",
    # Postgres only lets a role lock a row if it may change some column of it.
    "queues": "SELECT, UPDATE (created_at)",
    "jobs": "SELECT, UPDATE (status, attempt, lease_expires_at, result, failure_count,"
    " failure_reason, ready_at, finished_at)",
    "job_attempts": "SELECT, INSERT, UPDATE (finished_at, outcome, retry_delay_seconds,"
    " error_type, error_message)",
    "workers": "SELECT, INSERT, UPDATE (last_seen_at, stopping_at, stopped_at)",
}


def upgrade() -> None:
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {APP} TO taskflow_app")
    for table, rights in WORKER.items():
        op.execute(f"GRANT {rights} ON {table} TO taskflow_worker")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON {APP} FROM taskflow_app, taskflow_worker")
