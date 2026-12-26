import logging

from sqlalchemy import Engine, func, select

from taskflow.db.models import Job
from taskflow.domain.states import JobStatus
from taskflow.engine.finish import Outcome, end_attempt

logger = logging.getLogger(__name__)

BATCH_SIZE = 500

_LOST = Outcome(
    error_type="lease_expired",
    error_message="The worker stopped renewing its lease. It may have crashed or been cut off.",
)


def reap_batch(engine: Engine) -> int:
    """End attempts whose lease has expired, as failures, and return how many there were.

    Each has a transaction of its own, so a job that cannot be reaped does not hold up the others.
    """
    expired = Job.lease_expires_at < func.now()
    with engine.connect() as connection:
        found = connection.execute(
            select(Job.id, Job.attempt)
            .where(Job.status == JobStatus.RUNNING, expired)
            .order_by(Job.lease_expires_at)
            .limit(BATCH_SIZE)
        ).all()
    reaped, failure = 0, None
    for job_id, attempt in found:
        with engine.connect() as connection:  # if this fails, Postgres is away, so give up
            try:
                with connection.begin():
                    # The lease may have been renewed since. A locked row is being renewed,
                    # finished or reaped right now, so skip it.
                    status = end_attempt(
                        connection, job_id, attempt, _LOST, expired, skip_locked=True
                    )
            except Exception as error:
                failure = failure or error
                continue
        if status is not None:
            reaped += 1
            fields = {"job_id": job_id, "attempt": attempt, "status": status}
            logger.warning("Took a job back from a lost worker", extra={"fields": fields})
    if failure is not None:
        raise failure
    return reaped
