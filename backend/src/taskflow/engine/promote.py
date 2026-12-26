from sqlalchemy import Engine, func, select

from taskflow.db.models import Job
from taskflow.domain.states import JobStatus
from taskflow.engine.transitions import transition

BATCH_SIZE = 500


def promote_batch(engine: Engine) -> int:
    """Make retrying jobs pending once their backoff is over, and return how many there were.

    ready_at stays the time the retry was due. It decides the job's place in the queue.
    """
    with engine.begin() as connection:
        due = connection.scalars(
            select(Job.id)
            .where(Job.status == JobStatus.RETRYING, Job.ready_at <= func.now())
            .order_by(Job.ready_at)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)  # another scheduler has those
        ).all()
        if due:
            connection.execute(transition(JobStatus.PENDING).where(Job.id.in_(due)))
    return len(due)
