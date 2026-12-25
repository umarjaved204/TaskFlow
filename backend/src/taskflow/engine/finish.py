from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, func, update

from taskflow.db.models import ERROR_MESSAGE_LENGTH, ERROR_TYPE_LENGTH, Job, JobAttempt
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import Claim
from taskflow.engine.transitions import transition


@dataclass(frozen=True)
class Outcome:
    """How an attempt ended. It succeeded if error_type is None."""

    result: Any = None
    error_type: str | None = None
    error_message: str | None = None


def finish(engine: Engine, claim: Claim, outcome: Outcome) -> bool:
    """Record how the attempt ended. Returns False, changing nothing, if it no longer owns the job.

    The transition requires the job to be running, and the attempt number rules out a later claim.
    """
    target = JobStatus.COMPLETED if outcome.error_type is None else JobStatus.FAILED
    with engine.begin() as connection:
        job_id = connection.scalar(
            transition(target)
            .where(Job.id == claim.job_id, Job.attempt == claim.attempt)
            .values(result=outcome.result, lease_expires_at=None)
            .returning(Job.id)
        )
        if job_id is None:
            return False
        connection.execute(
            update(JobAttempt)
            .where(JobAttempt.job_id == claim.job_id, JobAttempt.attempt == claim.attempt)
            .values(
                finished_at=func.now(),
                error_type=_storable(outcome.error_type, ERROR_TYPE_LENGTH),
                error_message=_storable(outcome.error_message, ERROR_MESSAGE_LENGTH),
            )
        )
    return True


def _storable(text: str | None, length: int) -> str | None:
    """Handlers can raise anything. Recording that must not fail, or the job never ends."""
    if text is None:
        return None
    if len(text) > length:
        text = text[: length - 1] + "…"
    # Postgres refuses NUL characters and half surrogate pairs.
    return text.replace("\0", "�").encode(errors="replace").decode()
