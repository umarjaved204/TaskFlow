from uuid import UUID

from redis import Redis
from sqlalchemy import Engine, exists, func, select

from taskflow.broker import ready
from taskflow.db.models import Application, Job, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import transition

BATCH_SIZE = 500  # per queue


def dispatch_batch(engine: Engine, redis: Redis) -> int:
    """Dispatch one batch from every queue that has pending jobs.

    Passes over paused queues and disabled applications.

    Returns how many jobs there were.
    """
    redis.ping()  # fail here, before locking any rows
    with engine.connect() as connection:
        queue_ids = connection.scalars(
            select(Queue.id)
            .join(Application)
            .where(
                Queue.paused_at.is_(None),
                Application.disabled_at.is_(None),
                exists().where(Job.queue_id == Queue.id, Job.status == JobStatus.PENDING),
            )
        ).all()
    return sum(dispatch_queue(engine, redis, queue_id) for queue_id in queue_ids)


def dispatch_queue(engine: Engine, redis: Redis, queue_id: UUID) -> int:
    """Push the queue's best pending jobs to Redis and mark them queued.

    A queue with a concurrency limit gets no more than it has room for.
    """
    room = BATCH_SIZE
    with engine.begin() as connection:
        # Before the jobs, as in a claim. One dispatcher at a time, or two would fill the same room.
        limited = connection.execute(
            select(Queue.paused_at, Queue.concurrency_limit, Application.disabled_at)
            .join(Application)
            .where(Queue.id == queue_id, Queue.concurrency_limit.is_not(None))
            .with_for_update(key_share=True, of=Queue)
        ).one_or_none()
        if limited is not None:
            # A separate query, so that it counts from after the lock was granted.
            active = connection.execute(
                select(func.count()).where(
                    Job.queue_id == queue_id, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
                )
            ).scalar_one()
            room = min(BATCH_SIZE, limited.concurrency_limit - active)
            if limited.paused_at or limited.disabled_at or room <= 0:
                return 0
        jobs = connection.execute(
            select(Job.id, Job.queue_id, Job.score)
            .where(Job.queue_id == queue_id, Job.status == JobStatus.PENDING)
            .order_by(Job.score)
            .limit(room)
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
