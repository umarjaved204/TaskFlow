from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, func, insert, select, tuple_, update

from taskflow.db.models import Application, Job, JobAttempt, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import park, transition

LEASE = timedelta(seconds=30)


@dataclass(frozen=True)
class Claim:
    """One attempt at a job. Every later write about it must match both job_id and attempt."""

    job_id: UUID
    attempt: int
    task: str
    payload: Any
    timeout_seconds: int
    limited: bool = False  # whether its queue has a concurrency limit


class ClaimRefusedError(Exception):
    """The job's queue is paused or full, or its application is disabled.

    The job is pending again, unless its ID was outdated.
    """


def claim(engine: Engine, worker_id: UUID, job_id: UUID) -> Claim | None:
    """Take the job for this worker, or return None if it is no longer waiting to run.

    Raises ClaimRefusedError if its queue is paused or already runs as many jobs as it may, or if
    its application is disabled.

    If the dispatcher has the row locked, this waits for it. Never use SKIP LOCKED here: the job's
    ID has already left Redis, so skipping the job would lose it.
    """
    with engine.begin() as connection:
        # The queue first, then the job. Claims from one queue take turns, and pausing it waits for
        # its turn too, so no job starts after that. The lock does not hold up submissions.
        queue = connection.execute(
            select(Queue.id, Queue.application_id, Queue.paused_at, Queue.concurrency_limit)
            .where(Queue.id == select(Job.queue_id).where(Job.id == job_id).scalar_subquery())
            .with_for_update(key_share=True)
        ).one_or_none()
        if queue is None:
            return None
        limit = queue.concurrency_limit
        if (
            queue.paused_at is None
            and not _is_disabled(connection, queue.application_id)
            and (limit is None or _running(connection, queue.id) < limit)
        ):
            return _start(connection, worker_id, job_id, limited=limit is not None)
        connection.execute(park(job_id))
    raise ClaimRefusedError  # after the block, or it would undo the parking


def _is_disabled(connection: Connection, application_id: UUID) -> bool:
    """Call it with the queue locked, as disabling locks the queues too.

    Like _running, it must not be merged into the query that takes the lock.
    """
    query = select(Application.disabled_at.is_not(None)).where(Application.id == application_id)
    return connection.execute(query).scalar_one()


def _running(connection: Connection, queue_id: UUID) -> int:
    """Count the queue's running jobs. Call it with the queue locked, so that none can start.

    Do not merge it into the query that takes the lock: that one could count from before it waited.
    """
    query = select(func.count()).where(Job.queue_id == queue_id, Job.status == JobStatus.RUNNING)
    return connection.execute(query).scalar_one()


def _start(connection: Connection, worker_id: UUID, job_id: UUID, *, limited: bool) -> Claim | None:
    job = connection.execute(
        transition(JobStatus.RUNNING)
        .where(Job.id == job_id)
        .values(attempt=Job.attempt + 1, lease_expires_at=func.now() + LEASE)
        .returning(Job.id, Job.attempt, Job.task, Job.payload, Job.timeout_seconds, Job.ready_at)
    ).one_or_none()
    if job is None:
        return None
    connection.execute(
        insert(JobAttempt).values(
            job_id=job.id, attempt=job.attempt, worker_id=worker_id, ready_at=job.ready_at
        )
    )
    return Claim(job.id, job.attempt, job.task, job.payload, job.timeout_seconds, limited)


def renew(engine: Engine, claims: Sequence[Claim]) -> dict[tuple[UUID, int], bool]:
    """Restart the leases that this worker still holds.

    Returns the (job_id, attempt) of each, and whether that job has been asked to stop.
    """
    with engine.begin() as connection:
        held = connection.execute(
            update(Job)
            .where(
                Job.status == JobStatus.RUNNING,
                tuple_(Job.id, Job.attempt).in_([(c.job_id, c.attempt) for c in claims]),
            )
            .values(lease_expires_at=func.now() + LEASE)
            .returning(Job.id, Job.attempt, Job.cancel_requested_at)
        ).all()
    return {(job.id, job.attempt): job.cancel_requested_at is not None for job in held}
