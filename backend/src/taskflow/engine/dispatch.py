from redis import Redis
from sqlalchemy import Engine, select

from taskflow.broker import ready
from taskflow.db.models import Job
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import transition

BATCH_SIZE = 500


def dispatch_batch(engine: Engine, redis: Redis) -> int:
    """Push the oldest pending jobs to Redis, mark them queued, and return how many there were."""
    redis.ping()  # fail here, before locking any rows
    with engine.begin() as connection:
        jobs = connection.execute(
            select(Job.id, Job.queue_id, Job.ready_at)
            .where(Job.status == JobStatus.PENDING)
            .order_by(Job.ready_at)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)  # another dispatcher has those
        ).all()
        if jobs:
            # Push first. A crash after this leaves the jobs pending, and they are pushed again.
            # Marking them first could leave jobs queued that Redis has never seen.
            ready.push(redis, [(job.id, job.queue_id, job.ready_at) for job in jobs])
            connection.execute(
                transition(JobStatus.QUEUED).where(Job.id.in_([job.id for job in jobs]))
            )
    return len(jobs)
