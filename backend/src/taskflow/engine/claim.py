from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, func, insert, select, tuple_, update

from taskflow.db.models import Job, JobAttempt, Queue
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


class ClaimRefusedError(Exception):
    """The job's queue is paused. The job is pending again, unless its ID was outdated."""


def claim(engine: Engine, worker_id: UUID, job_id: UUID) -> Claim | None:
    """Take the job for this worker, or return None if it is no longer waiting to run.

    Raises ClaimRefusedError if its queue is paused.

    If the dispatcher has the row locked, this waits for it. Never use SKIP LOCKED here: the job's
    ID has already left Redis, so skipping the job would lose it.
    """
    with engine.begin() as connection:
        # The queue first, then the job. Claims from one queue take turns, and pausing it waits for
        # its turn too, so no job starts after that. The lock does not hold up submissions.
        queue = connection.execute(
            select(Queue.paused_at)
            .where(Queue.id == select(Job.queue_id).where(Job.id == job_id).scalar_subquery())
            .with_for_update(key_share=True)
        ).one_or_none()
        if queue is None:
            return None
        if queue.paused_at is None:
            return _start(connection, worker_id, job_id)
        connection.execute(park(job_id))
    raise ClaimRefusedError  # after the block, or it would undo the parking


def _start(connection: Connection, worker_id: UUID, job_id: UUID) -> Claim | None:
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
    return Claim(job.id, job.attempt, job.task, job.payload, job.timeout_seconds)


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
