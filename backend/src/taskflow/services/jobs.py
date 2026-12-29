from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, and_, func, literal, null, select, update
from sqlalchemy.orm import Session

from taskflow.db.models import Job, JobAttempt, Queue, Schedule
from taskflow.domain.json_values import check_size
from taskflow.domain.states import JobStatus
from taskflow.engine.submit import insert_job, is_full
from taskflow.engine.transitions import transition
from taskflow.services import audit
from taskflow.services.errors import (
    ConflictError,
    IdempotencyKeyReusedError,
    JobLimitError,
    NotFoundError,
)
from taskflow.services.queues import get_queue

type JobRow = Row[*tuple[Any, ...]]

_JOB = (
    Job.id,
    Job.task,
    Job.status,
    Job.priority,
    Job.timeout_seconds,
    Job.max_retries,
    Job.failure_count,
    Job.failure_reason,
    Job.cancel_requested_at,
    Job.scheduled_for,
    Job.ready_at,
    Job.created_at,
)
# Everything except the payload and the result, which can be large.
_SUMMARY = (*_JOB, Queue.name.label("queue"), Schedule.name.label("schedule"))


def submit_job(
    session: Session,
    application_id: UUID,
    *,
    queue: str,
    task: str,
    payload: object,
    timeout_seconds: int | None,
    max_retries: int | None,
    priority: int = 0,
    run_at: datetime | None = None,
    idempotency_key: str | None = None,
    request_hash: bytes | None = None,
    max_unfinished: int = 0,
) -> tuple[JobRow, bool]:
    """Store a job, or find the one its key already created. Also returns whether it is new.

    A run_at that has passed means now. The payload must already have passed check_json. A key
    needs the hash of its request. Refused if the application has max_unfinished jobs, unless that
    is 0 or the job already exists.
    """
    check_size(payload)
    target = get_queue(session, application_id, queue)
    # Before the insert, so that a refused payload never reaches the disk.
    if is_full(session, application_id, max_unfinished):
        original = _find_original(session, application_id, idempotency_key, request_hash)
        if original is None:
            raise JobLimitError(
                f"An application can have at most {max_unfinished} unfinished job(s). "
                "Try again once some have finished."
            )
        return original, False
    while True:
        new = insert_job(
            session,
            target,
            task=task,
            payload=payload,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            priority=priority,
            run_at=run_at,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            # What get_job would find, without asking again.
            returning=(
                *_JOB,
                Job.payload,
                Job.result,
                literal(target.name).label("queue"),
                null().label("schedule"),
                null().label("error_type"),
                null().label("error_message"),
            ),
        )
        if new is not None:
            return new, True

        # If the original is deleted before it has been read, its key is free again.
        original = _find_original(session, application_id, idempotency_key, request_hash)
        if original is not None:
            return original, False


def _find_original(
    session: Session, application_id: UUID, idempotency_key: str | None, request_hash: bytes | None
) -> JobRow | None:
    """Return the job that this key created, or None if there is none (any more)."""
    if idempotency_key is None:
        return None
    original = session.execute(
        select(Job.id, Job.request_hash).where(
            Job.application_id == application_id, Job.idempotency_key == idempotency_key
        )
    ).one_or_none()
    if original is None:
        return None
    if original.request_hash != request_hash:
        raise IdempotencyKeyReusedError(
            "This idempotency key was already used for a different request."
        )
    try:
        return get_job(session, application_id, original.id)
    except NotFoundError:
        return None


def get_job(session: Session, application_id: UUID, job_id: UUID) -> JobRow:
    row = session.execute(
        select(*_SUMMARY, Job.payload, Job.result, JobAttempt.error_type, JobAttempt.error_message)
        .join(Queue, Queue.id == Job.queue_id)
        .outerjoin(Schedule, Schedule.id == Job.schedule_id)
        # The latest attempt. There is none until a worker claims the job.
        .outerjoin(JobAttempt, and_(JobAttempt.job_id == Job.id, JobAttempt.attempt == Job.attempt))
        .where(Job.id == job_id, Job.application_id == application_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("There is no such job.")
    return row


def _lock(session: Session, application_id: UUID, job_id: UUID) -> JobStatus:
    """Return the job's status, which nobody else can change until the transaction ends."""
    status = session.scalar(
        select(Job.status)
        .where(Job.id == job_id, Job.application_id == application_id)
        .with_for_update()
    )
    if status is None:
        raise NotFoundError("There is no such job.")
    return status


def cancel_job(session: Session, application_id: UUID, job_id: UUID, *, actor: str) -> JobRow:
    """Cancel a job that is waiting, or ask the worker of a running one to stop it."""
    status = _lock(session, application_id, job_id)
    if status in (JobStatus.COMPLETED, JobStatus.FAILED):
        raise ConflictError(f"The job has already {status}.")
    if status is not JobStatus.CANCELLED:
        # The first request counts. Its ID may stay in Redis: a cancelled job cannot be claimed.
        change = (
            update(Job).where(Job.cancel_requested_at.is_(None))
            if status is JobStatus.RUNNING
            else transition(JobStatus.CANCELLED)
        )
        changed = session.scalar(
            change.where(Job.id == job_id).values(cancel_requested_at=func.now()).returning(Job.id)
        )
        if changed is not None:
            audit.record(
                session, application_id, actor=actor, action="job.cancel", target=f"job:{job_id}"
            )
    return get_job(session, application_id, job_id)


def retry_job(session: Session, application_id: UUID, job_id: UUID, *, actor: str) -> JobRow:
    """Run a failed job again, with all of its retries. Its attempts stay in its history."""
    status = _lock(session, application_id, job_id)
    if status is not JobStatus.FAILED:
        raise ConflictError(f"Only a failed job can be retried. This one is {status}.")
    session.execute(
        transition(JobStatus.PENDING)
        .where(Job.id == job_id)
        .values(failure_count=0, failure_reason=None, ready_at=func.now())
    )
    audit.record(session, application_id, actor=actor, action="job.retry", target=f"job:{job_id}")
    return get_job(session, application_id, job_id)


def list_attempts(session: Session, application_id: UUID, job_id: UUID) -> Sequence[JobAttempt]:
    """Oldest first."""
    owned = select(Job.id).where(Job.id == job_id, Job.application_id == application_id)
    if session.scalar(owned) is None:
        raise NotFoundError("There is no such job.")
    return session.scalars(
        select(JobAttempt).where(JobAttempt.job_id == job_id).order_by(JobAttempt.attempt)
    ).all()


def list_jobs(
    session: Session,
    application_id: UUID,
    *,
    queue: str | None,
    status: JobStatus | None,
    before: UUID | None,
    limit: int,
) -> Sequence[JobRow]:
    """Newest first. IDs sort by creation time, so "before" is a position that stays put."""
    query = (
        select(*_SUMMARY)
        .join(Queue, Queue.id == Job.queue_id)
        .outerjoin(Schedule, Schedule.id == Job.schedule_id)
        .where(Job.application_id == application_id)
        .order_by(Job.id.desc())
        .limit(limit)
    )
    if queue is not None:
        query = query.where(Job.queue_id == get_queue(session, application_id, queue).id)
    if status is not None:
        query = query.where(Job.status == status)
    if before is not None:
        query = query.where(Job.id < before)
    return session.execute(query).all()
