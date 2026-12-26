import logging

from redis import Redis
from sqlalchemy import Engine, select

from taskflow.broker import ready
from taskflow.db.models import Job
from taskflow.domain.states import JobStatus

logger = logging.getLogger(__name__)

PAGE_SIZE = 500


def reconcile(engine: Engine, redis: Redis) -> int:
    """Push the ID of every queued job again, and return how many were missing from Redis.

    An ID that is already there stays as it is. A job may be claimed between the read and the push,
    which leaves an outdated ID, but a claim only succeeds for a job that is waiting to run.
    """
    missing = 0
    query = (
        select(Job.id, Job.queue_id, Job.ready_at)
        .where(Job.status == JobStatus.QUEUED)
        .order_by(Job.id)
        .limit(PAGE_SIZE)
    )
    page = query
    while True:
        with engine.connect() as connection:
            jobs = connection.execute(page).all()
        if not jobs:
            break
        missing += ready.push(redis, [(job.id, job.queue_id, job.ready_at) for job in jobs])
        page = query.where(Job.id > jobs[-1].id)
    if missing:
        logger.warning("Put missing job IDs back in Redis", extra={"fields": {"count": missing}})
    return missing
