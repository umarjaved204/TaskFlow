from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Connection, Engine, func, select, update

from taskflow.db.models import ERROR_MESSAGE_LENGTH, ERROR_TYPE_LENGTH, Job, JobAttempt, Queue
from taskflow.domain.retry import retry_delay
from taskflow.domain.states import AttemptOutcome, FailureReason, JobStatus
from taskflow.engine.claim import Claim
from taskflow.engine.transitions import transition


@dataclass(frozen=True)
class Outcome:
    """How an attempt ended. It succeeded if there is no error and it was not released."""

    result: Any = None
    error_type: str | None = None
    error_message: str | None = None
    retryable: bool = True  # only matters if there is an error
    released: bool = False


# The worker stopped the handler, because it is shutting down or the job is to be cancelled.
RELEASED = Outcome(released=True)


def finish(engine: Engine, claim: Claim, outcome: Outcome) -> JobStatus | None:
    """Record how the attempt ended and return the job's new status.

    Returns None, changing nothing, if the attempt no longer owns the job.
    """
    with engine.begin() as connection:
        return end_attempt(connection, claim.job_id, claim.attempt, outcome)


def end_attempt(
    connection: Connection,
    job_id: UUID,
    attempt: int,
    outcome: Outcome,
    *conditions: ColumnElement[bool],
    skip_locked: bool = False,
) -> JobStatus | None:
    """End an attempt in the caller's transaction. Every way that one can end comes through here.

    The job must be running, and the attempt number rules out a later claim. Returns None, changing
    nothing, if either is wrong or if the job does not meet the extra conditions.
    """
    job = connection.execute(
        select(
            Job.failure_count,
            Job.max_retries,
            Job.cancel_requested_at,
            Queue.retry_initial_delay_seconds,
            Queue.retry_multiplier,
            Queue.retry_max_delay_seconds,
        )
        .join(Queue, Queue.id == Job.queue_id)
        .where(
            Job.id == job_id,
            Job.attempt == attempt,
            Job.status == JobStatus.RUNNING,
            *conditions,
        )
        .with_for_update(of=Job, skip_locked=skip_locked)
    ).one_or_none()
    if job is None:
        return None

    changes: dict[str, Any] = {"result": outcome.result, "lease_expires_at": None}
    delay = None
    if outcome.error_type is None and not outcome.released:
        target, ended = JobStatus.COMPLETED, AttemptOutcome.COMPLETED
    elif job.cancel_requested_at is not None:  # or the job would run again
        target, ended = JobStatus.CANCELLED, AttemptOutcome.CANCELLED
    elif outcome.released:
        target, ended = JobStatus.PENDING, AttemptOutcome.RELEASED
        changes["ready_at"] = func.now()
    else:
        ended = AttemptOutcome.FAILED
        changes["failure_count"] = job.failure_count + 1
        if outcome.retryable:
            delay = retry_delay(
                job.failure_count + 1,
                max_retries=job.max_retries,
                initial_delay=job.retry_initial_delay_seconds,
                multiplier=job.retry_multiplier,
                max_delay=job.retry_max_delay_seconds,
            )
        if delay is None:
            target = JobStatus.FAILED
            changes["failure_reason"] = (
                FailureReason.RETRIES_EXHAUSTED
                if outcome.retryable
                else FailureReason.NON_RETRYABLE
            )
        else:
            target = JobStatus.RETRYING
            changes["ready_at"] = func.now() + timedelta(seconds=delay)
    connection.execute(transition(target).where(Job.id == job_id).values(**changes))
    connection.execute(
        update(JobAttempt)
        .where(JobAttempt.job_id == job_id, JobAttempt.attempt == attempt)
        .values(
            finished_at=func.now(),
            outcome=ended,
            retry_delay_seconds=delay,
            error_type=_storable(outcome.error_type, ERROR_TYPE_LENGTH),
            error_message=_storable(outcome.error_message, ERROR_MESSAGE_LENGTH),
        )
    )
    return target


def _storable(text: str | None, length: int) -> str | None:
    """Handlers can raise anything. Recording that must not fail, or the job never ends."""
    if text is None:
        return None
    if len(text) > length:
        text = text[: length - 1] + "…"
    # Postgres refuses NUL characters and half surrogate pairs.
    return text.replace("\0", "�").encode(errors="replace").decode()
