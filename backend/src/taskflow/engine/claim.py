from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, func, insert, tuple_, update

from taskflow.db.models import Job, JobAttempt
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import transition

LEASE = timedelta(seconds=30)


@dataclass(frozen=True)
class Claim:
    """One attempt at a job. Every later write about it must match both job_id and attempt."""

    job_id: UUID
    attempt: int
    task: str
    payload: Any
    timeout_seconds: int


def claim(engine: Engine, worker_id: UUID, job_id: UUID) -> Claim | None:
    """Take the job for this worker, or return None if it is no longer waiting to run.

    If the dispatcher has the row locked, this waits for it. Never use SKIP LOCKED here: the job's
    ID has already left Redis, so skipping the job would lose it.
    """
    with engine.begin() as connection:
        job = connection.execute(
            transition(JobStatus.RUNNING)
            .where(Job.id == job_id)
            .values(attempt=Job.attempt + 1, lease_expires_at=func.now() + LEASE)
            .returning(
                Job.id, Job.attempt, Job.task, Job.payload, Job.timeout_seconds, Job.ready_at
            )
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
