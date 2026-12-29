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
from taskflow.domain.states import FINISHED, JobStatus
from taskflow.engine.claim import LEASE, Claim, ClaimRefusedError, claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import RELEASED, Outcome, finish
from taskflow.engine.reap import reap_batch

type AddJobs = Callable[..., set[str]]


def attempts(engine: Engine, job_id: UUID) -> list[Any]:
    with engine.connect() as connection:
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        return list(connection.execute(query))


def test_a_claim_sets_the_lease_and_records_the_attempt(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    assert claim(worker_engine, worker_id, job_id) == Claim(job_id, 1, "t", {}, 60)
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
    engine: Engine,
    worker_engine: Engine,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    status: JobStatus,
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(status=status, finished_at=func.now() if status in FINISHED else None)
        )
    assert claim(worker_engine, worker_id, job_id) is None
    assert claim(worker_engine, worker_id, uuid4()) is None
    assert attempts(engine, job_id) == []


@pytest.mark.parametrize("status", JobStatus)
def test_a_paused_queue_refuses_claims_and_revives_nothing(
    engine: Engine,
    worker_engine: Engine,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    status: JobStatus,
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(status=status, finished_at=func.now() if status in FINISHED else None)
        )
        connection.execute(update(Queue).where(Queue.id == queue_id).values(paused_at=func.now()))
        before = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
    with pytest.raises(ClaimRefusedError):
        claim(worker_engine, worker_id, job_id)
    with engine.connect() as connection:
        after = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
    # The place in the queue, the attempt number and the failure count stay as they were.
    parked = {"status": JobStatus.PENDING} if status is JobStatus.QUEUED else {}
    assert after._asdict() == {**before._asdict(), **parked}
    assert attempts(engine, job_id) == []


def test_if_the_attempt_cannot_be_recorded_the_job_is_not_claimed(
    engine: Engine, worker_engine: Engine, queue_id: UUID, add_jobs: AddJobs
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with pytest.raises(Exception, match="fk_job_attempts_worker_id"):
        claim(worker_engine, uuid4(), job_id)  # no such worker
    with engine.connect() as connection:
        job = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
    assert (job.status, job.attempt, job.lease_expires_at) == ("pending", 0, None)


def test_two_claimers_with_the_same_id_get_one_claim(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    for job in add_jobs(engine, queue_id, 20):
        job_id = UUID(job)
        together = Barrier(2)
        results: list[Claim | None] = []

        def run(job_id: UUID = job_id, together: Barrier = together) -> None:
            together.wait()
            results.append(claim(worker_engine, worker_id, job_id))  # noqa: B023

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
    worker_engine: Engine,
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
    claimer = Thread(target=lambda: claims.append(claim(worker_engine, worker_id, job_id)))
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


def test_waiting_for_the_lock_of_the_queue_is_not_running_time(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    claimer = Thread(target=claim, args=(worker_engine, worker_id, job_id))
    with engine.begin() as holder:  # as another claim from the same queue would
        holder.execute(select(Queue.id).where(Queue.id == queue_id).with_for_update())
        claimer.start()
        wait_for_lock_waiters(engine, 1)
        time.sleep(0.2)
        released_at = holder.scalar(select(func.clock_timestamp()))
    claimer.join(10)
    [attempt] = attempts(engine, job_id)
    assert attempt.started_at > released_at
    assert job_lease(engine, job_id) == attempt.started_at + LEASE


def job_lease(engine: Engine, job_id: UUID) -> Any:
    with engine.connect() as connection:
        return connection.scalar(select(Job.lease_expires_at).where(Job.id == job_id))


def set_limit(engine: Engine, queue_id: UUID, limit: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Queue).where(Queue.id == queue_id).values(concurrency_limit=limit)
        )


def wait_for_lock_waiters(engine: Engine, count: int) -> None:
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        while (connection.scalar(waiting) or 0) < count:
            assert time.monotonic() < deadline, f"fewer than {count} are waiting"
            time.sleep(0.02)


def test_two_claims_together_cannot_pass_a_limit_of_one(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    set_limit(engine, queue_id, 1)
    ids = [UUID(job_id) for job_id in add_jobs(engine, queue_id, 2)]
    together = Barrier(2)
    results: list[str] = []

    def run(job_id: UUID) -> None:
        together.wait(10)
        try:
            claim(worker_engine, worker_id, job_id)
            results.append("claimed")
        except ClaimRefusedError:
            results.append("refused")

    threads = [Thread(target=run, args=(job_id,)) for job_id in ids]
    # Hold both jobs until both claims wait. Without the queue's lock, both would have counted no
    # running jobs by then, and both would go through.
    with engine.begin() as holder:
        holder.execute(select(Job.id).where(Job.id.in_(ids)).with_for_update())
        for thread in threads:
            thread.start()
        wait_for_lock_waiters(engine, 2)
    for thread in threads:
        thread.join(10)
    assert sorted(results) == ["claimed", "refused"]
    with engine.connect() as connection:
        found = connection.scalars(select(Job.status).where(Job.id.in_(ids)))
        assert sorted(found) == ["pending", "running"]


@pytest.mark.parametrize("ending", ["success", "error", "release", "cancel", "lost worker"])
def test_however_a_job_ends_it_frees_its_place(
    engine: Engine,
    worker_engine: Engine,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    ending: str,
) -> None:
    set_limit(engine, queue_id, 1)
    first, second = (UUID(job_id) for job_id in add_jobs(engine, queue_id, 2))
    mine = claim(worker_engine, worker_id, first)
    assert mine is not None
    with pytest.raises(ClaimRefusedError):
        claim(worker_engine, worker_id, second)
    this_job = update(Job).where(Job.id == first)
    if ending == "lost worker":
        with engine.begin() as connection:
            connection.execute(this_job.values(lease_expires_at=func.now() - LEASE))
        assert reap_batch(engine) >= 1
    else:
        if ending == "cancel":
            with engine.begin() as connection:
                connection.execute(this_job.values(cancel_requested_at=func.now()))
        outcomes = {"success": Outcome("ok"), "error": Outcome(error_type="E")}
        assert finish(worker_engine, mine, outcomes.get(ending, RELEASED)) is not None
    assert claim(worker_engine, worker_id, second) is not None


def test_a_claim_does_not_hold_up_submissions(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    set_limit(engine, queue_id, 1)
    job_id = UUID(add_jobs(engine, queue_id).pop())
    claimer = Thread(target=claim, args=(worker_engine, worker_id, job_id))
    with engine.begin() as holder:  # stops the claim halfway, while it has the queue locked
        holder.execute(select(Job.id).where(Job.id == job_id).with_for_update())
        claimer.start()
        wait_for_lock_waiters(engine, 1)
        started = time.monotonic()
        add_jobs(engine, queue_id)
        assert time.monotonic() - started < 1
        assert claimer.is_alive()
    claimer.join(10)
    assert len(attempts(engine, job_id)) == 1
