"""What a cancel request does to an attempt, however that attempt ends."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select, update

from taskflow.db.models import Job, JobAttempt
from taskflow.engine.claim import Claim, claim, renew
from taskflow.engine.finish import RELEASED, Outcome, finish
from taskflow.engine.reap import reap_batch


def stored(engine: Engine, job_id: UUID) -> tuple[Any, Any]:
    """The job and its only attempt."""
    with engine.connect() as connection:
        job = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        return job, connection.execute(query).one()


@pytest.fixture
def mine(
    engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: Callable[..., set[str]]
) -> Claim:
    """A running job with retries left, which has been asked to stop."""
    job_id = UUID(add_jobs(engine, queue_id).pop())
    claimed = claim(engine, worker_id, job_id)
    assert claimed is not None
    assert renew(engine, [claimed]) == {(job_id, 1): False}
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(max_retries=5, cancel_requested_at=func.now())
        )
    assert renew(engine, [claimed]) == {(job_id, 1): True}
    return claimed


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome(error_type="ValueError", error_message="no"),
        Outcome(error_type="E", error_message="never", retryable=False),
        Outcome(error_type="timeout", error_message="too long"),
        RELEASED,
    ],
    ids=["error", "permanent error", "timeout", "release"],
)
def test_an_attempt_that_does_not_succeed_ends_in_cancelled(
    engine: Engine, worker_id: UUID, mine: Claim, outcome: Outcome
) -> None:
    assert finish(engine, mine, outcome) == "cancelled"
    job, attempt = stored(engine, mine.job_id)
    assert (job.failure_count, job.failure_reason, job.lease_expires_at) == (0, None, None)
    assert (attempt.outcome, attempt.retry_delay_seconds) == ("cancelled", None)
    assert (attempt.error_type, attempt.error_message) == (
        outcome.error_type,
        outcome.error_message,
    )
    assert attempt.finished_at is not None
    assert claim(engine, worker_id, mine.job_id) is None


def test_the_reaper_cancels_the_job_of_a_dead_worker(
    engine: Engine, worker_id: UUID, mine: Claim
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == mine.job_id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    while reap_batch(engine):
        pass
    job, attempt = stored(engine, mine.job_id)
    assert (job.status, job.failure_count) == ("cancelled", 0)
    assert (attempt.outcome, attempt.error_type) == ("cancelled", "lease_expired")
    assert claim(engine, worker_id, mine.job_id) is None


def test_a_job_that_succeeds_first_is_completed(engine: Engine, mine: Claim) -> None:
    assert finish(engine, mine, Outcome("ok")) == "completed"
    job, attempt = stored(engine, mine.job_id)
    assert (job.status, job.result, attempt.outcome) == ("completed", "ok", "completed")
