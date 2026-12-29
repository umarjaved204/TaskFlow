from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from redis import Redis
from sqlalchemy import Engine, func, select, update

from taskflow.broker import ready
from taskflow.db.models import Job, JobAttempt
from taskflow.engine.claim import Claim, claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import RELEASED, Outcome, finish
from taskflow.engine.reap import reap_batch

type AddJobs = Callable[..., set[str]]


def job_row(engine: Engine, job_id: UUID) -> Any:
    with engine.connect() as connection:
        return connection.execute(select(Job.__table__).where(Job.id == job_id)).one()


def attempts(engine: Engine, job_id: UUID) -> Sequence[Any]:
    with engine.connect() as connection:
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        return connection.execute(query.order_by(JobAttempt.attempt)).all()


@pytest.fixture
def mine(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> Claim:
    """A running job that has failed twice before, and has no retries left."""
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(
            update(Job).where(Job.id == job_id).values(max_retries=2, failure_count=2, attempt=2)
        )
    claimed = claim(worker_engine, worker_id, job_id)
    assert claimed is not None
    return claimed


def test_a_release_leaves_the_retry_budget_alone(
    engine: Engine, worker_engine: Engine, worker_id: UUID, mine: Claim
) -> None:
    assert finish(worker_engine, mine, RELEASED) == "pending"
    job = job_row(engine, mine.job_id)
    assert (job.failure_count, job.failure_reason, job.lease_expires_at) == (2, None, None)
    [released] = attempts(engine, mine.job_id)
    assert (released.outcome, released.error_type) == ("released", None)
    assert released.retry_delay_seconds is None
    assert released.finished_at is not None

    again = claim(worker_engine, worker_id, mine.job_id)
    assert again is not None
    assert again.attempt == mine.attempt + 1
    assert finish(worker_engine, mine, Outcome("late")) is None  # the first worker is out
    assert finish(worker_engine, again, Outcome("ok")) == "completed"
    assert job_row(engine, mine.job_id).failure_count == 2


def test_a_released_job_waits_from_its_release(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    mine: Claim,
) -> None:
    [before] = add_jobs(engine, queue_id)
    finish(worker_engine, mine, RELEASED)
    [after] = add_jobs(engine, queue_id)
    [released] = attempts(engine, mine.job_id)
    assert job_row(engine, mine.job_id).ready_at == released.finished_at
    while dispatch_batch(engine, redis):
        pass
    assert redis.zrange(ready.key(queue_id), 0, -1) == [
        job_id.encode() for job_id in (before, str(mine.job_id), after)
    ]
    claim(worker_engine, worker_id, mine.job_id)
    assert attempts(engine, mine.job_id)[1].ready_at == released.finished_at


def test_a_release_after_the_lease_was_reaped_changes_nothing(
    engine: Engine, worker_engine: Engine, mine: Claim
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == mine.job_id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    while reap_batch(engine):
        pass
    before = job_row(engine, mine.job_id), attempts(engine, mine.job_id)
    assert before[0].status == "failed"
    assert finish(worker_engine, mine, RELEASED) is None
    assert (job_row(engine, mine.job_id), attempts(engine, mine.job_id)) == before
