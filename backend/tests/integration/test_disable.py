"""Disabling and enabling an application while workers claim its jobs."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import Any
from uuid import UUID

import pytest
from redis import Redis
from sqlalchemy import Engine, func, insert, select, text, update
from sqlalchemy.orm import Session

from taskflow.broker import ready
from taskflow.db.models import AuditRecord, Job, JobAttempt, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import ClaimRefusedError, claim, renew
from taskflow.engine.dispatch import dispatch_batch, dispatch_queue
from taskflow.engine.finish import Outcome, finish
from taskflow.services.applications import disable_application, enable_application

type AddJobs = Callable[..., set[str]]


@pytest.fixture
def application_id(engine: Engine, queue_id: UUID) -> UUID:
    with engine.connect() as connection:
        query = select(Queue.application_id).where(Queue.id == queue_id)
        return connection.execute(query).scalar_one()


def disable(engine: Engine, application_id: UUID) -> None:
    with Session(engine) as session, session.begin():
        disable_application(session, application_id, actor="test")


def enable(engine: Engine, application_id: UUID) -> None:
    with Session(engine) as session, session.begin():
        enable_application(session, application_id, actor="test")


def add_queue(engine: Engine, like: UUID, name: str) -> UUID:
    """Another queue in the same application."""
    settings = [c.name for c in Queue.__table__.columns if c.name not in ("id", "name")]
    with engine.begin() as connection:
        row = connection.execute(
            select(*(Queue.__table__.c[name] for name in settings)).where(Queue.id == like)
        ).one()
        return connection.scalars(
            insert(Queue).values(**row._mapping, name=name).returning(Queue.id)
        ).one()


def started(engine: Engine, application_id: UUID) -> int:
    with engine.connect() as connection:
        query = select(func.count()).select_from(JobAttempt).join(Job)
        return connection.scalar(query.where(Job.application_id == application_id)) or 0


def in_redis(redis: Redis, queue_id: UUID) -> list[str]:
    members: Any = redis.zrange(ready.key(queue_id), 0, -1)
    return [member.decode() for member in members]


def wait_for_waiters(engine: Engine, count: int) -> None:
    """Wait until this many connections wait for a lock."""
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher:
        while (watcher.scalar(waiting) or 0) < count:
            assert time.monotonic() < deadline, f"fewer than {count} are waiting"
            time.sleep(0.02)


def test_disabling_is_prompt_and_final_while_eight_slots_keep_claiming(
    engine: Engine, queue_id: UUID, application_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    queues = [queue_id, add_queue(engine, queue_id, "b"), add_queue(engine, queue_id, "c")]
    batches = [add_jobs(engine, queue, 2000) for queue in queues]
    ids = [UUID(job) for group in zip(*batches, strict=True) for job in group]
    lock = Lock()

    def keep_claiming() -> bool:
        """Claim without a break until refused. False if the jobs ran out first."""
        while True:
            with lock:
                if not ids:
                    return False
                job_id = ids.pop()
            try:
                claim(engine, worker_id, job_id)
            except ClaimRefusedError:
                return True

    with ThreadPoolExecutor(8) as pool:
        slots = [pool.submit(keep_claiming) for _ in range(8)]
        deadline = time.monotonic() + 10
        while started(engine, application_id) < 100:
            assert time.monotonic() < deadline
        sent = time.monotonic()
        disable(engine, application_id)
        took = time.monotonic() - sent
        at_return = started(engine, application_id)
        assert all(slot.result(10) for slot in slots)
    assert took < 1
    assert started(engine, application_id) == at_return


def test_disabling_waits_for_a_claim_that_has_begun(
    engine: Engine, queue_id: UUID, application_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    job_id = UUID(add_jobs(engine, add_queue(engine, queue_id, "b")).pop())
    with ThreadPoolExecutor(2) as pool:
        with engine.begin() as holder:  # stops the claim halfway, at the job's row
            holder.execute(select(Job.id).where(Job.id == job_id).with_for_update())
            claiming = pool.submit(claim, engine, worker_id, job_id)
            wait_for_waiters(engine, 1)
            disabling = pool.submit(disable, engine, application_id)
            wait_for_waiters(engine, 2)
            assert not disabling.done()
        assert claiming.result(10) is not None
        disabling.result(10)


@pytest.mark.parametrize("limit", [None, 5])
def test_a_claim_that_waited_for_the_disabling_is_refused(
    engine: Engine,
    queue_id: UUID,
    application_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    limit: int | None,
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Queue).values(concurrency_limit=limit).where(Queue.id == queue_id)
        )
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with ThreadPoolExecutor(1) as pool:
        with Session(engine) as session, session.begin():
            disable_application(session, application_id, actor="test")
            claiming = pool.submit(claim, engine, worker_id, job_id)
            wait_for_waiters(engine, 1)
        with pytest.raises(ClaimRefusedError):
            claiming.result(10)
    with engine.connect() as connection:
        job = connection.execute(select(Job.status, Job.attempt).where(Job.id == job_id)).one()
    assert tuple(job) == (JobStatus.PENDING, 0)


@pytest.mark.parametrize("limit", [None, 2])
def test_running_jobs_finish_and_nothing_follows_them(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    application_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    limit: int | None,
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Queue).values(concurrency_limit=limit).where(Queue.id == queue_id)
        )
    mine = claim(engine, worker_id, UUID(add_jobs(engine, queue_id).pop()))
    assert mine is not None
    disable(engine, application_id)
    add_jobs(engine, queue_id, 3)
    assert renew(engine, [mine]) == {(mine.job_id, 1): False}
    assert finish(engine, mine, Outcome(result="done")) == JobStatus.COMPLETED
    if limit is not None:  # what a worker does when a job in a limited queue ends
        assert dispatch_queue(engine, redis, queue_id) == 0
    dispatch_batch(engine, redis)
    assert in_redis(redis, queue_id) == []
    with engine.connect() as connection:
        result = connection.scalar(select(Job.result).where(Job.id == mine.job_id))
    assert result == "done"


def test_jobs_keep_their_order_and_paused_queues_stay_paused(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    application_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    paused = add_queue(engine, queue_id, "paused")
    held = UUID(add_jobs(engine, paused).pop())
    with engine.begin() as connection:
        connection.execute(update(Queue).values(paused_at=func.now()).where(Queue.id == paused))
    ids = [add_jobs(engine, queue_id).pop() for _ in range(5)]
    while dispatch_batch(engine, redis):
        pass
    disable(engine, application_id)
    for job_id in (ids[2], ids[0]):  # two of them are popped and refused
        redis.zrem(ready.key(queue_id), job_id)
        with pytest.raises(ClaimRefusedError):
            claim(engine, worker_id, UUID(job_id))
    ids.append(add_jobs(engine, queue_id).pop())  # as a retry that comes due would be
    dispatch_batch(engine, redis)
    assert in_redis(redis, queue_id) == [ids[1], ids[3], ids[4]]

    enable(engine, application_id)
    while dispatch_batch(engine, redis):
        pass
    assert in_redis(redis, queue_id) == ids
    assert all(claim(engine, worker_id, UUID(job_id)) for job_id in ids)
    assert in_redis(redis, paused) == []
    with pytest.raises(ClaimRefusedError):
        claim(engine, worker_id, held)


def test_other_applications_notice_nothing(
    engine: Engine,
    redis: Redis,
    new_queue: Callable[[], UUID],
    application_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    other = new_queue()
    [job_id] = add_jobs(engine, other)
    with Session(engine) as session, session.begin():  # not even while it is being disabled
        disable_application(session, application_id, actor="test")
        while dispatch_batch(engine, redis):
            pass
        assert in_redis(redis, other) == [job_id]
        assert claim(engine, worker_id, UUID(job_id)) is not None


def test_only_real_changes_are_recorded(engine: Engine, application_id: UUID) -> None:
    for change in (enable, disable, disable, enable, enable):
        change(engine, application_id)
    with engine.connect() as connection:
        records = connection.execute(
            select(AuditRecord.action, AuditRecord.target, AuditRecord.actor)
            .where(AuditRecord.application_id == application_id)
            .order_by(AuditRecord.id)
        ).all()
    target = f"application:{application_id}"
    assert [tuple(record) for record in records] == [
        ("application.disable", target, "test"),
        ("application.enable", target, "test"),
    ]
