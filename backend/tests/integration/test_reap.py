import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Thread
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select, text, update

from taskflow.db.models import Job, JobAttempt
from taskflow.domain.states import JobStatus
from taskflow.engine import reap
from taskflow.engine.claim import Claim, claim, renew
from taskflow.engine.finish import Outcome, end_attempt, finish
from taskflow.engine.reap import reap_batch

type AddJobs = Callable[..., set[str]]
type NewClaims = Callable[[int], list[Claim]]


def job_row(engine: Engine, job_id: UUID) -> Any:
    with engine.connect() as connection:
        return connection.execute(select(Job.__table__).where(Job.id == job_id)).one()


def everything(engine: Engine, job_id: UUID) -> tuple[Any, Any]:
    with engine.connect() as connection:
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        attempts = connection.execute(query.order_by(JobAttempt.attempt)).all()
    return job_row(engine, job_id), attempts


def expire(engine: Engine, claims: list[Claim]) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id.in_([c.job_id for c in claims]))
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )


def together(*actions: Callable[[], object]) -> None:
    """Run these in threads that are released at the same moment."""
    barrier = Barrier(len(actions))

    def run(action: Callable[[], object]) -> None:
        barrier.wait()
        action()

    threads = [Thread(target=run, args=(action,)) for action in actions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()


@pytest.fixture
def new_claims(engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs) -> NewClaims:
    """A function that adds running jobs with one retry each. No other job is running."""
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.status == JobStatus.RUNNING)
            .values(status=JobStatus.COMPLETED, finished_at=func.now())
        )

    def new(count: int) -> list[Claim]:
        ids = [UUID(job_id) for job_id in add_jobs(engine, queue_id, count)]
        with engine.begin() as connection:
            connection.execute(update(Job).where(Job.id.in_(ids)).values(max_retries=1))
        claims = [claim(engine, worker_id, job_id) for job_id in ids]
        return [found for found in claims if found is not None]

    return new


def test_only_expired_leases_are_reaped_and_each_counts_as_a_failure(
    engine: Engine, new_claims: NewClaims
) -> None:
    lost, held = new_claims(2)
    expire(engine, [lost])
    before = everything(engine, held.job_id)
    assert reap_batch(engine) == 1
    assert reap_batch(engine) == 0
    assert everything(engine, held.job_id) == before

    job, [attempt] = everything(engine, lost.job_id)
    assert (job.status, job.failure_count, job.lease_expires_at) == ("retrying", 1, None)
    assert (attempt.outcome, attempt.error_type) == ("failed", "lease_expired")
    assert attempt.finished_at is not None
    assert attempt.retry_delay_seconds > 0
    assert job.ready_at > attempt.finished_at


@pytest.mark.parametrize("claimed_again", [False, True], ids=["reaped", "claimed again"])
@pytest.mark.parametrize("late", ["result", "error", "renewal"])
def test_a_late_write_changes_nothing(
    engine: Engine, worker_id: UUID, new_claims: NewClaims, claimed_again: bool, late: str
) -> None:
    [old] = new_claims(1)
    expire(engine, [old])
    reap_batch(engine)
    if claimed_again:
        with engine.begin() as connection:  # skip the backoff
            connection.execute(
                update(Job).where(Job.id == old.job_id).values(status=JobStatus.QUEUED)
            )
        new = claim(engine, worker_id, old.job_id)
        assert new is not None
        assert new.attempt == 2
    before = everything(engine, old.job_id)
    if late == "renewal":
        assert renew(engine, [old]) == {}
    else:
        outcome = Outcome("late") if late == "result" else Outcome(None, "E", "late")
        assert finish(engine, old, outcome) is None
    assert everything(engine, old.job_id) == before


def test_two_reapers_count_one_failure_per_job(engine: Engine, new_claims: NewClaims) -> None:
    claims = new_claims(50)
    expire(engine, claims)
    counts: list[int] = []
    together(*[lambda: counts.append(reap_batch(engine))] * 2)
    while reaped := reap_batch(engine):
        counts.append(reaped)
    assert sum(counts) == 50
    for lost in claims:
        job = job_row(engine, lost.job_id)
        assert (job.status, job.failure_count) == ("retrying", 1)


def test_if_a_result_meets_the_reaper_exactly_one_wins(
    engine: Engine, new_claims: NewClaims
) -> None:
    for _ in range(20):
        [mine] = new_claims(1)
        expire(engine, [mine])
        stored: list[JobStatus | None] = []
        reaped: list[int] = []
        together(
            lambda: stored.append(finish(engine, mine, Outcome("ok"))),  # noqa: B023
            lambda: reaped.append(reap_batch(engine)),  # noqa: B023
        )
        job, [attempt] = everything(engine, mine.job_id)
        if stored == ["completed"]:
            assert reaped == [0]
            assert (job.status, job.result, job.failure_count) == ("completed", "ok", 0)
            assert attempt.error_type is None
        else:
            assert (stored, reaped) == ([None], [1])
            assert (job.status, job.result, job.failure_count) == ("retrying", None, 1)
            assert attempt.error_type == "lease_expired"


def test_a_renewal_beats_a_reaper_that_saw_the_lease_expired(
    engine: Engine, new_claims: NewClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    [mine] = new_claims(1)
    expire(engine, [mine])

    def renew_first(*args: Any, **options: Any) -> JobStatus | None:
        assert renew(engine, [mine])
        return end_attempt(*args, **options)

    monkeypatch.setattr(reap, "end_attempt", renew_first)
    assert reap_batch(engine) == 0
    job, [attempt] = everything(engine, mine.job_id)
    assert (job.status, job.failure_count, attempt.finished_at) == ("running", 0, None)


def test_a_reaper_does_not_wait_for_a_locked_job(engine: Engine, new_claims: NewClaims) -> None:
    locked, free = new_claims(2)
    expire(engine, [locked, free])
    with engine.begin() as other:
        other.execute(select(Job.id).where(Job.id == locked.job_id).with_for_update())
        assert reap_batch(engine) == 1  # would hang here if it waited
    assert job_row(engine, free.job_id).status == "retrying"
    assert reap_batch(engine) == 1


def test_a_job_that_cannot_be_reaped_does_not_hold_up_the_others(
    engine: Engine, new_claims: NewClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims = new_claims(3)
    expire(engine, claims)
    seen: list[UUID] = []

    def fail_on_the_first(connection: Any, job_id: UUID, *args: Any, **options: Any) -> Any:
        seen.append(job_id)
        status = end_attempt(connection, job_id, *args, **options)
        if job_id == seen[0]:
            raise ValueError("bad row")  # after its writes, which must be undone
        return status

    monkeypatch.setattr(reap, "end_attempt", fail_on_the_first)
    with pytest.raises(ValueError, match="bad row"):  # so that the scheduler logs it
        reap_batch(engine)
    statuses = {c.job_id: job_row(engine, c.job_id).status for c in claims}
    assert statuses.pop(seen[0]) == "running"
    assert list(statuses.values()) == ["retrying", "retrying"]


def test_the_scheduler_does_not_wait_forever_for_postgres(
    engine: Engine, new_claims: NewClaims, tmp_path: Path
) -> None:
    [lost] = new_claims(1)
    path = tmp_path / "scheduler.log"
    with path.open("wb") as stream:
        process = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"], stderr=stream)
    try:
        with engine.begin() as other:
            other.execute(text("LOCK TABLE jobs"))
            deadline = time.monotonic() + 20  # 5 s, and time to start
            while "failed; it will be tried again" not in path.read_text():
                assert time.monotonic() < deadline
                time.sleep(0.05)
        expire(engine, [lost])
        deadline = time.monotonic() + 15
        while job_row(engine, lost.job_id).status != "retrying":
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        process.terminate()
        process.wait(10)
