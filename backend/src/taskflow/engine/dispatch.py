from uuid import UUID

from redis import Redis
from sqlalchemy import Engine, exists, select

from taskflow.broker import ready
from taskflow.db.models import Job, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import transition

BATCH_SIZE = 500  # per queue


def dispatch_batch(engine: Engine, redis: Redis) -> int:
    """Dispatch one batch from every queue that has pending jobs and is not paused.

    Returns how many jobs there were.
    """
    redis.ping()  # fail here, before locking any rows
    with engine.connect() as connection:
        queue_ids = connection.scalars(
            select(Queue.id).where(
                Queue.paused_at.is_(None),
                exists().where(Job.queue_id == Queue.id, Job.status == JobStatus.PENDING),
            )
        ).all()
    return sum(_dispatch_queue(engine, redis, queue_id) for queue_id in queue_ids)


def _dispatch_queue(engine: Engine, redis: Redis, queue_id: UUID) -> int:
    """Push the queue's best pending jobs to Redis and mark them queued."""
    with engine.begin() as connection:
        jobs = connection.execute(
            select(Job.id, Job.queue_id, Job.score)
            .where(Job.queue_id == queue_id, Job.status == JobStatus.PENDING)
            .order_by(Job.score)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)  # another dispatcher has those
        ).all()
        if jobs:
            # Push first. A crash after this leaves the jobs pending, and they are pushed again.
            # Marking them first could leave jobs queued that Redis has never seen.
            ready.push(redis, [(job.id, job.queue_id, job.score) for job in jobs])
            connection.execute(
                transition(JobStatus.QUEUED).where(Job.id.in_([job.id for job in jobs]))
            )
    return len(jobs)
