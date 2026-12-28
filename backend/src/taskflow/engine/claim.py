from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Connection,
    Engine,
    Row,
    exists,
    func,
    insert,
    literal,
    select,
    tuple_,
    update,
)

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
        if queue.paused_at is None:
            started = _start(connection, worker_id, job_id, queue)
            if started is not None:
                return started
        parked = connection.execute(park(job_id).returning(Job.id)).one_or_none()
        if queue.paused_at is None and parked is None:
            return None  # nothing was refused: the job was not waiting
    raise ClaimRefusedError  # after the block, or it would undo the parking


def _start(
    connection: Connection, worker_id: UUID, job_id: UUID, queue: Row[*tuple[Any, ...]]
) -> Claim | None:
    """Start the job if it is waiting, its application is enabled and its queue has room.

    Call it with the queue locked: no other job of the queue can then start, and disabling the
    application locks the queue too. Do not merge the two conditions into the query that takes the
    lock, which could see the state from before it waited. One statement does all the rest, because
    every other claim from this queue waits meanwhile.
    """
    start = (
        transition(JobStatus.RUNNING)
        .where(
            Job.id == job_id,
            exists().where(
                Application.id == queue.application_id, Application.disabled_at.is_(None)
            ),
        )
        # Not now(), which is the time before the wait for the queue's lock.
        .values(attempt=Job.attempt + 1, lease_expires_at=func.clock_timestamp() + LEASE)
        .returning(
            Job.id,
            Job.attempt,
            Job.task,
            Job.payload,
            Job.timeout_seconds,
            Job.ready_at,
            Job.lease_expires_at,
        )
    )
    if queue.concurrency_limit is not None:
        running = (
            select(func.count())
            .where(Job.queue_id == queue.id, Job.status == JobStatus.RUNNING)
            .correlate(None)
            .scalar_subquery()
        )
        start = start.where(running < queue.concurrency_limit)
    started = start.cte("started")
    record = insert(JobAttempt).from_select(
        ["job_id", "attempt", "worker_id", "ready_at", "started_at"],
        select(
            started.c.id,
            started.c.attempt,
            literal(worker_id),
            started.c.ready_at,
            started.c.lease_expires_at - LEASE,
        ),
    )
    job = connection.execute(select(started).add_cte(record.cte("recorded"))).one_or_none()
    if job is None:
        return None
    limited = queue.concurrency_limit is not None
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
