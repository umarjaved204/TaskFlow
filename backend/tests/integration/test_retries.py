import time
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from redis import Redis
from sqlalchemy import Engine, func, select, update

from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_redis
from taskflow.db.models import Job, JobAttempt, Queue
from taskflow.engine.claim import Claim, claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import Outcome, finish
from taskflow.engine.promote import promote_batch
from taskflow.worker.child import Child
from taskflow.worker.lease import Heartbeat
from taskflow.worker.slot import Slot

type AddJobs = Callable[..., set[str]]

ERROR = Outcome(error_type="ValueError", error_message="no")


def job_row(engine: Engine, job_id: UUID) -> Any:
    with engine.connect() as connection:
        return connection.execute(select(Job.__table__).where(Job.id == job_id)).one()


def attempts(engine: Engine, job_id: UUID) -> Sequence[Any]:
    with engine.connect() as connection:
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        return connection.execute(query.order_by(JobAttempt.attempt)).all()


def claimed(engine: Engine, worker_id: UUID, job_id: UUID) -> Claim:
    found = claim(engine, worker_id, job_id)
    assert found is not None
    return found


def promote_all(engine: Engine) -> None:
    while promote_batch(engine):
        pass


@pytest.fixture
def new_job(engine: Engine, queue_id: UUID, add_jobs: AddJobs) -> Callable[[int], UUID]:
    """A function that adds a job with this many retries. The first waits 0.5 to 1 s."""
    with engine.begin() as connection:
        connection.execute(
            update(Queue).where(Queue.id == queue_id).values(retry_initial_delay_seconds=1)
        )

    def new(max_retries: int) -> UUID:
        job_id = UUID(add_jobs(engine, queue_id).pop())
        with engine.begin() as connection:
            connection.execute(update(Job).where(Job.id == job_id).values(max_retries=max_retries))
        return job_id

    return new


@pytest.mark.parametrize("max_retries", [0, 2])
def test_a_job_fails_for_good_after_its_retries(
    engine: Engine, worker_id: UUID, new_job: Callable[[int], UUID], max_retries: int
) -> None:
    job_id = new_job(max_retries)
    for number in range(1, max_retries + 1):
        assert finish(engine, claimed(engine, worker_id, job_id), ERROR) == "retrying"
        job = job_row(engine, job_id)
        assert (job.failure_count, job.failure_reason, job.lease_expires_at) == (number, None, None)
        assert claim(engine, worker_id, job_id) is None  # not before it is promoted
        with engine.begin() as connection:  # skip the wait
            connection.execute(update(Job).where(Job.id == job_id).values(ready_at=func.now()))
        promote_all(engine)
    assert finish(engine, claimed(engine, worker_id, job_id), ERROR) == "failed"

    job = job_row(engine, job_id)
    assert (job.failure_count, job.failure_reason) == (max_retries + 1, "retries_exhausted")
    history = attempts(engine, job_id)
    assert [row.outcome for row in history] == ["failed"] * (max_retries + 1)
    assert [row.retry_delay_seconds is None for row in history] == [False] * max_retries + [True]


def test_a_retry_that_succeeds_completes_the_job(
    engine: Engine, worker_id: UUID, new_job: Callable[[int], UUID]
) -> None:
    job_id = new_job(1)
    finish(engine, claimed(engine, worker_id, job_id), ERROR)
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == job_id).values(ready_at=func.now()))
    promote_all(engine)
    assert finish(engine, claimed(engine, worker_id, job_id), Outcome("ok")) == "completed"
    job = job_row(engine, job_id)
    assert (job.result, job.failure_count, job.failure_reason) == ("ok", 1, None)
    assert [row.outcome for row in attempts(engine, job_id)] == ["failed", "completed"]


def test_writing_the_same_failure_twice_counts_it_once(
    engine: Engine, worker_id: UUID, new_job: Callable[[int], UUID]
) -> None:
    job_id = new_job(5)
    mine = claimed(engine, worker_id, job_id)
    assert finish(engine, mine, ERROR) == "retrying"
    before = job_row(engine, job_id), attempts(engine, job_id)
    assert finish(engine, mine, ERROR) is None  # as when the first reply was lost
    assert (job_row(engine, job_id), attempts(engine, job_id)) == before
    assert before[0].failure_count == 1


def test_ready_at_is_when_the_retry_was_due(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    new_job: Callable[[int], UUID],
) -> None:
    """So waiting time leaves the backoff out, and the retry queues behind jobs that were ready
    before it was due, but ahead of jobs that came later."""
    retried = new_job(1)
    finish(engine, claimed(engine, worker_id, retried), ERROR)
    [before] = add_jobs(engine, queue_id)
    [first] = attempts(engine, retried)
    due = job_row(engine, retried).ready_at
    assert 0.5 <= first.retry_delay_seconds <= 1
    assert abs(due - first.finished_at - timedelta(seconds=first.retry_delay_seconds)) < timedelta(
        milliseconds=1
    )
    promote_all(engine)
    assert job_row(engine, retried).status == "retrying"  # too early

    time.sleep(1.1)
    [after] = add_jobs(engine, queue_id)
    promote_all(engine)
    while dispatch_batch(engine, redis):
        pass
    assert redis.zrange(ready.key(queue_id), 0, -1) == [
        job_id.encode() for job_id in (before, str(retried), after)
    ]

    claimed(engine, worker_id, retried)
    second = attempts(engine, retried)[1]
    assert second.ready_at == due
    waited = second.started_at - second.ready_at
    assert timedelta(0) <= waited < second.started_at - first.finished_at - timedelta(seconds=0.4)


@pytest.mark.parametrize("max_retries", [0, 5])
def test_a_permanent_error_is_final_whatever_retries_are_left(
    engine: Engine, worker_id: UUID, new_job: Callable[[int], UUID], max_retries: int
) -> None:
    job_id = new_job(max_retries)
    permanent = Outcome(error_type="E", error_message="no", retryable=False)
    assert finish(engine, claimed(engine, worker_id, job_id), permanent) == "failed"
    job = job_row(engine, job_id)
    assert (job.failure_count, job.failure_reason) == (1, "non_retryable")
    [attempt] = attempts(engine, job_id)
    assert (attempt.outcome, attempt.retry_delay_seconds) == ("failed", None)


def test_which_failures_of_a_real_handler_are_retried(
    engine: Engine,
    queue_id: UUID,
    worker_id: UUID,
    new_job: Callable[[int], UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(Path(__file__).parents[1] / "handlers")
    expected = {
        "fail": ("retrying", None, "ValueError"),
        "nope": ("retrying", None, "unknown_task"),
        "die": ("retrying", None, "process_died"),
        "sleep": ("retrying", None, "timeout"),
        "refuse": ("failed", "non_retryable", "NonRetryableError"),
        "refuse_by_subclass": ("failed", "non_retryable", "NoSuchAccountError"),
        "return_a_set": ("failed", "non_retryable", "invalid_result"),
        "return_too_much": ("failed", "non_retryable", "result_too_large"),
    }
    ids = {task: new_job(5) for task in expected}
    with engine.begin() as connection:
        for task, job_id in ids.items():
            connection.execute(
                update(Job).where(Job.id == job_id).values(task=task, payload=20, timeout_seconds=1)
            )
    child = Child(["sample_handlers"], worker_id)
    with connect_redis(Settings(), socket_timeout=ready.POP_SECONDS + 5) as redis:
        while dispatch_batch(engine, redis):
            pass
        slot = Slot(engine, redis, worker_id, child, Heartbeat(engine))
        deadline = time.monotonic() + 45
        done = 0
        while done < len(ids):
            assert time.monotonic() < deadline
            done += slot.run_next([queue_id]) is not None
    child.kill()

    found = {}
    for task, job_id in ids.items():
        [attempt] = attempts(engine, job_id)
        job = job_row(engine, job_id)
        found[task] = (job.status, job.failure_reason, attempt.error_type)
    assert found == expected
