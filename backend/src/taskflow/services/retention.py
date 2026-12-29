"""Deletes what is no longer needed. The scheduler runs this every hour."""

from datetime import timedelta

from sqlalchemy import Engine, delete, func, select, text

from taskflow.db.models import Job, JobAttempt

BATCH_SIZE = 1000
JOBS_TIMEOUT_MS = 60_000


def delete_jobs(engine: Engine, keep: timedelta) -> int:
    """Delete one batch of jobs that finished longer ago than this, with their attempts.

    Returns how many there were. An unfinished job has no finish time, so it is never deleted.
    """
    with engine.begin() as connection:
        # 1000 of the largest jobs can take longer than the scheduler otherwise waits. They would be
        # the first batch every time, so nothing would ever be deleted.
        connection.execute(text(f"SET LOCAL statement_timeout = {JOBS_TIMEOUT_MS}"))
        old = connection.scalars(
            select(Job.id)
            .where(Job.finished_at < func.now() - keep)
            .order_by(Job.finished_at)
            .limit(BATCH_SIZE)
            # Another scheduler has the locked ones, or a client is retrying them.
            .with_for_update(skip_locked=True)
        ).all()
        if old:
            connection.execute(delete(JobAttempt).where(JobAttempt.job_id.in_(old)))
            connection.execute(delete(Job).where(Job.id.in_(old)))
    return len(old)
