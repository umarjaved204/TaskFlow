import time
from collections.abc import Callable
from datetime import timedelta
from threading import Barrier, Thread
from typing import Any
from uuid import UUID, uuid4

import pytest
from redis import Redis
from sqlalchemy import Engine, func, select, text, update

from taskflow.broker import ready
from taskflow.db.models import Job, JobAttempt, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import LEASE, Claim, ClaimRefusedError, claim
from taskflow.engine.dispatch import dispatch_batch

type AddJobs = Callable[..., set[str]]


def attempts(engine: Engine, job_id: UUID) -> list[Any]:
    with engine.connect() as connection:
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        return list(connection.execute(query))


def test_a_claim_sets_the_lease_and_records_the_attempt(
    engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    assert claim(engine, worker_id, job_id) == Claim(job_id, 1, "t", {}, 60)
    with engine.connect() as connection:
        job = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
        now = connection.scalar(select(func.now()))
    assert now is not None
    assert (job.status, job.attempt) == ("running", 1)
    assert LEASE - timedelta(seconds=5) < job.lease_expires_at - now <= LEASE
    [attempt] = attempts(engine, job_id)
    assert (attempt.attempt, attempt.worker_id) == (1, worker_id)
    assert attempt.ready_at == job.ready_at
    assert attempt.started_at == job.lease_expires_at - LEASE


@pytest.mark.parametrize(
    "status", [status for status in JobStatus if status not in ("pending", "queued")]
)
def test_a_job_that_is_not_waiting_cannot_be_claimed(
    engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs, status: JobStatus
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == job_id).values(status=status))
    assert claim(engine, worker_id, job_id) is None
    assert claim(engine, worker_id, uuid4()) is None
    assert attempts(engine, job_id) == []


@pytest.mark.parametrize("status", JobStatus)
def test_a_paused_queue_refuses_claims_and_revives_nothing(
    engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs, status: JobStatus
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == job_id).values(status=status))
        connection.execute(update(Queue).where(Queue.id == queue_id).values(paused_at=func.now()))
        before = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
    with pytest.raises(ClaimRefusedError):
        claim(engine, worker_id, job_id)
    with engine.connect() as connection:
        after = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
    # The place in the queue, the attempt number and the failure count stay as they were.
    parked = {"status": JobStatus.PENDING} if status is JobStatus.QUEUED else {}
    assert after._asdict() == {**before._asdict(), **parked}
    assert attempts(engine, job_id) == []


def test_if_the_attempt_cannot_be_recorded_the_job_is_not_claimed(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with pytest.raises(Exception, match="fk_job_attempts_worker_id"):
        claim(engine, uuid4(), job_id)  # no such worker
    with engine.connect() as connection:
        job = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
    assert (job.status, job.attempt, job.lease_expires_at) == ("pending", 0, None)


def test_two_claimers_with_the_same_id_get_one_claim(
    engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    for job in add_jobs(engine, queue_id, 20):
        job_id = UUID(job)
        together = Barrier(2)
        results: list[Claim | None] = []

        def run(job_id: UUID = job_id, together: Barrier = together) -> None:
            together.wait()
            results.append(claim(engine, worker_id, job_id))  # noqa: B023

        threads = [Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert len(results) == 2
        assert results.count(None) == 1
        assert len(attempts(engine, job_id)) == 1


def test_a_claim_during_dispatch_waits_and_then_succeeds(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    while dispatch_batch(engine, redis):  # jobs left by other tests
        pass
    job_id = UUID(add_jobs(engine, queue_id).pop())
    claims: list[Claim | None] = []
    claimer = Thread(target=lambda: claims.append(claim(engine, worker_id, job_id)))
    push = ready.push

    def push_then_let_a_worker_in(*args: Any) -> None:
        """The ID is in Redis, and the dispatcher has not committed yet."""
        push(*args)
        claimer.start()
        waiting = text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        deadline = time.monotonic() + 10
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            while not connection.scalar(waiting):
                assert claimer.is_alive(), "the claim did not wait"
                assert time.monotonic() < deadline
                time.sleep(0.02)

    monkeypatch.setattr(ready, "push", push_then_let_a_worker_in)
    assert dispatch_batch(engine, redis) == 1
    claimer.join(10)
    assert claims == [Claim(job_id, 1, "t", {}, 60)]
