from uuid import UUID

from sqlalchemy import Update, func, update

from taskflow.db.models import Job
from taskflow.domain.states import FINISHED, JobStatus, sources


def transition(target: JobStatus) -> Update:
    """An UPDATE that only touches jobs allowed to move to the target state.

    Every status change starts from this. Add which jobs with .where(). If no row changes, another
    process moved the job first, and the caller must not act as if it had won.
    """
    return (
        update(Job)
        .where(Job.status.in_(sources(target)))
        .values(status=target, finished_at=func.now() if target in FINISHED else None)
    )


def park(job_id: UUID) -> Update:
    """An UPDATE that makes a job pending again after a worker popped its ID but may not run it.

    Two things differ from transition(PENDING). It leaves failed, retrying and scheduled jobs
    alone, because the ID may be outdated. And it matches pending jobs too, so that it waits for a
    dispatcher that has pushed the ID and not yet marked the job. Otherwise the job would end up
    queued without an ID in Redis.
    """
    return (
        update(Job)
        .where(Job.id == job_id, Job.status.in_([JobStatus.PENDING, JobStatus.QUEUED]))
        .values(status=JobStatus.PENDING)
    )
