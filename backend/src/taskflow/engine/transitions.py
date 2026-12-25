from sqlalchemy import Update, update

from taskflow.db.models import Job
from taskflow.domain.states import JobStatus, sources


def transition(target: JobStatus) -> Update:
    """An UPDATE that only touches jobs allowed to move to the target state.

    Every status change starts from this. Add which jobs with .where(). If no row changes, another
    process moved the job first, and the caller must not act as if it had won.
    """
    return update(Job).where(Job.status.in_(sources(target))).values(status=target)
