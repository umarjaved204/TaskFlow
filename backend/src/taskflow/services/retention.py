"""Deletes what is no longer needed. The scheduler runs this every hour."""

from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement, Engine, delete, exists, func, or_, select, text
from sqlalchemy.orm import InstrumentedAttribute

from taskflow.db.models import AdminSession, AuditRecord, Job, JobAttempt, LoginThrottle, Worker
from taskflow.services.login_throttle import WINDOW
from taskflow.services.workers import LISTED_FOR

BATCH_SIZE = 1000
JOBS_TIMEOUT_MS = 60_000
KEEP_AUDIT_RECORDS = timedelta(days=365)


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


def delete_workers(engine: Engine) -> int:
    """Delete workers that stopped or have long been silent, once their attempts are gone.

    A silent one may only have been cut off. It adds itself again with its next sign of life.
    """
    return _delete(
        engine,
        Worker.id,
        or_(Worker.stopped_at.is_not(None), Worker.last_seen_at < func.now() - LISTED_FOR)
        & ~exists().where(JobAttempt.worker_id == Worker.id),
    )


def delete_sessions(engine: Engine) -> int:
    return _delete(engine, AdminSession.token_hash, AdminSession.expires_at <= func.now())


def delete_sign_in_counters(engine: Engine) -> int:
    return _delete(
        engine, LoginThrottle.key, LoginThrottle.window_started_at <= func.now() - WINDOW
    )


def delete_audit_records(engine: Engine) -> int:
    return _delete(engine, AuditRecord.id, AuditRecord.created_at < func.now() - KEEP_AUDIT_RECORDS)


def _delete(engine: Engine, key: InstrumentedAttribute[Any], is_old: ColumnElement[bool]) -> int:
    """Delete one batch of old rows, passing over locked ones, and return how many there were."""
    with engine.begin() as connection:
        old = connection.scalars(
            select(key).where(is_old).limit(BATCH_SIZE).with_for_update(skip_locked=True)
        ).all()
        if not old:
            return 0
        # Asks again whether they are old, now that they are locked: a worker may have started a
        # job just before, and then deleting it would fail.
        return connection.execute(delete(key.class_).where(key.in_(old), is_old)).rowcount
