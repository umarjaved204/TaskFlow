import io
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from threading import Barrier, Thread
from typing import Any
from uuid import UUID

import pytest
from redis import Redis, RedisError
from sqlalchemy import Engine, create_engine, func, select, update

from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_redis
from taskflow.db.models import Job, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine import dispatch
from taskflow.engine.claim import claim
from taskflow.engine.dispatch import dispatch_batch, dispatch_queue
from taskflow.engine.finish import Outcome, finish
from taskflow.engine.loop import Loop
from taskflow.engine.promote import promote_batch
from taskflow.engine.reconcile import reconcile

type AddJobs = Callable[..., set[str]]


def statuses(engine: Engine, queue_id: UUID) -> list[JobStatus]:
    """The different statuses found among the queue's jobs."""
    with engine.connect() as connection:
        query = select(Job.status).where(Job.queue_id == queue_id).distinct()
        return list(connection.scalars(query))


def in_redis(redis: Redis, queue_id: UUID) -> list[str]:
    members: Any = redis.zrange(ready.key(queue_id), 0, -1)
    return [member.decode() for member in members]


def eventually(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 15
    while not check():
        assert time.monotonic() < deadline, "it did not happen within 15 seconds"
        time.sleep(0.05)


def test_oldest_job_first_scored_by_ready_at(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs
) -> None:
    ids = [add_jobs(engine, queue_id).pop() for _ in range(3)]
    dispatch_batch(engine, redis)
    assert in_redis(redis, queue_id) == ids
    assert statuses(engine, queue_id) == [JobStatus.QUEUED]
    with engine.connect() as connection:
        ready_at = connection.scalar(select(Job.ready_at).where(Job.id == UUID(ids[0])))
    assert ready_at is not None
    assert redis.zscore(ready.key(queue_id), ids[0]) == ready_at.timestamp()


@pytest.fixture
def mixed(engine: Engine, queue_id: UUID, add_jobs: AddJobs) -> list[str]:
    """Pending jobs of different ages and priorities, in the order they should run."""
    ids = []
    for minutes_old, priority in ((10, 0), (0, 9), (8, 0), (3, 4), (0, 1), (0, 0)):
        [job_id] = add_jobs(engine, queue_id)
        with engine.begin() as connection:
            connection.execute(
                update(Job)
                .where(Job.id == UUID(job_id))
                .values(ready_at=Job.created_at - timedelta(minutes=minutes_old), priority=priority)
            )
        ids.append(job_id)
    return ids


def test_priority_9_overtakes_jobs_up_to_9_minutes_older(
    engine: Engine, redis: Redis, queue_id: UUID, mixed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # One at a time, so that Postgres has to pick the best one, not only Redis.
    monkeypatch.setattr(dispatch, "BATCH_SIZE", 1)
    for number in range(1, len(mixed) + 1):
        dispatch_batch(engine, redis)
        assert in_redis(redis, queue_id) == mixed[:number]


def test_rebuilding_redis_keeps_the_order(
    engine: Engine, redis: Redis, queue_id: UUID, mixed: list[str]
) -> None:
    dispatch_batch(engine, redis)
    before = redis.zrange(ready.key(queue_id), 0, -1, withscores=True)
    redis.delete(ready.key(queue_id))
    assert reconcile(engine, redis) >= len(mixed)  # other tests leave queued jobs too
    assert redis.zrange(ready.key(queue_id), 0, -1, withscores=True) == before
    assert in_redis(redis, queue_id) == mixed


def test_a_retried_job_keeps_its_priority(
    engine: Engine, redis: Redis, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    [urgent] = add_jobs(engine, queue_id)
    this_job = update(Job).where(Job.id == UUID(urgent))
    with engine.begin() as connection:
        connection.execute(this_job.values(priority=2, max_retries=1))
    mine = claim(engine, worker_id, UUID(urgent))
    assert mine is not None
    assert finish(engine, mine, Outcome(error_type="E")) == "retrying"
    [older] = add_jobs(engine, queue_id)
    with engine.begin() as connection:  # skip the backoff, but stay younger than the other job
        connection.execute(this_job.values(ready_at=func.now()))
    while promote_batch(engine):
        pass
    dispatch_batch(engine, redis)
    assert in_redis(redis, queue_id) == [urgent, older]
    with engine.connect() as connection:
        job = connection.execute(
            select(Job.priority, Job.ready_at, Job.score).where(Job.id == UUID(urgent))
        ).one()
    assert job.priority == 2
    assert job.score == pytest.approx(job.ready_at.timestamp() - 120, abs=1e-5)


def test_a_long_backlog_does_not_hold_up_another_queue(
    engine: Engine,
    redis: Redis,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dispatch, "BATCH_SIZE", 10)
    long, short = new_queue(), new_queue()
    add_jobs(engine, long, 50)
    ids = add_jobs(engine, short, 5)  # younger than every job in the other queue
    dispatch_batch(engine, redis)
    assert len(in_redis(redis, long)) == 10
    assert set(in_redis(redis, short)) == ids


def test_a_paused_queue_is_passed_over(
    engine: Engine,
    redis: Redis,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
) -> None:
    paused, other = new_queue(), new_queue()
    waiting, ids = add_jobs(engine, paused), add_jobs(engine, other)
    this_queue = update(Queue).where(Queue.id == paused)
    with engine.begin() as connection:
        connection.execute(this_queue.values(paused_at=func.now()))
    while dispatch_batch(engine, redis):  # ends, although jobs are still pending
        pass
    assert (set(in_redis(redis, paused)), set(in_redis(redis, other))) == (set(), ids)
    assert statuses(engine, paused) == [JobStatus.PENDING]
    with engine.begin() as connection:
        connection.execute(this_queue.values(paused_at=None))
    dispatch_batch(engine, redis)
    assert set(in_redis(redis, paused)) == waiting


def test_a_limited_queue_gets_only_what_it_can_run(
    engine: Engine, redis: Redis, queue_id: UUID, worker_id: UUID, mixed: list[str]
) -> None:
    this_queue = update(Queue).where(Queue.id == queue_id)

    def dispatch_all() -> list[str]:
        while dispatch_batch(engine, redis):  # ends, although jobs are still pending
            pass
        return in_redis(redis, queue_id)

    with engine.begin() as connection:
        connection.execute(this_queue.values(concurrency_limit=3))
    assert dispatch_all() == mixed[:3]
    redis.zrem(ready.key(queue_id), mixed[0])
    mine = claim(engine, worker_id, UUID(mixed[0]))
    assert mine is not None
    assert dispatch_all() == mixed[1:3]  # a running job takes up a place too
    assert finish(engine, mine, Outcome("ok")) == "completed"
    assert dispatch_all() == mixed[1:4]

    with engine.begin() as connection:
        connection.execute(this_queue.values(concurrency_limit=5, paused_at=func.now()))
    assert dispatch_queue(engine, redis, queue_id) == 0  # a worker calls this one directly
    with engine.begin() as connection:
        connection.execute(this_queue.values(concurrency_limit=2, paused_at=None))
    assert dispatch_all() == mixed[1:4]  # over the new limit, so no more are added
    with engine.begin() as connection:
        connection.execute(this_queue.values(concurrency_limit=None))
    assert dispatch_all() == mixed[1:]


def test_two_dispatchers_do_not_fill_the_same_room(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs
) -> None:
    add_jobs(engine, queue_id, 20)
    with engine.begin() as connection:
        connection.execute(update(Queue).where(Queue.id == queue_id).values(concurrency_limit=3))
    together = Barrier(4)

    def run() -> None:
        together.wait(10)
        dispatch_queue(engine, redis, queue_id)

    threads = [Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(in_redis(redis, queue_id)) == 3


def test_dying_between_the_push_and_the_commit_loses_nothing(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs
) -> None:
    while dispatch_batch(engine, redis):  # jobs left by other tests, or it dies at their queue
        pass
    ids = add_jobs(engine, queue_id)
    script = """
import os
from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.engine.dispatch import dispatch_batch

push = ready.push
def push_then_die(*args):
    push(*args)
    os._exit(9)

ready.push = push_then_die
dispatch_batch(connect_postgres(Settings(), pool_size=1), connect_redis(Settings()))
"""
    died = subprocess.run([sys.executable, "-c", script], timeout=30, check=False)  # noqa: S603
    assert died.returncode == 9
    assert set(in_redis(redis, queue_id)) == ids  # it got as far as the push
    assert statuses(engine, queue_id) == [JobStatus.PENDING]

    redis.delete(ready.key(queue_id))  # so that only a second push can put it back

    def dispatched() -> bool:  # Postgres may need a moment to drop the dead process's lock
        dispatch_batch(engine, redis)
        return statuses(engine, queue_id) == [JobStatus.QUEUED]

    eventually(dispatched)
    assert set(in_redis(redis, queue_id)) == ids


def test_a_failed_push_leaves_jobs_pending(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_jobs(engine, queue_id)

    def fail(*_: object) -> None:
        raise RedisError

    monkeypatch.setattr(ready, "push", fail)
    with pytest.raises(RedisError):
        dispatch_batch(engine, redis)
    assert statuses(engine, queue_id) == [JobStatus.PENDING]


def test_redis_is_checked_before_postgres_is_touched(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nothing listens on port 1, so whichever is used first is the one that fails.
    engine = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/x")
    monkeypatch.setenv("TASKFLOW_REDIS_URL", "redis://127.0.0.1:1/0")
    started = time.monotonic()
    with pytest.raises(RedisError):
        dispatch_batch(engine, connect_redis(Settings()))
    assert time.monotonic() - started < 3  # one try, not the client's default of ten retries


def test_two_dispatchers_lose_no_jobs(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatch, "BATCH_SIZE", 10)
    ids = add_jobs(engine, queue_id, 500)
    together = Barrier(2)
    counts = [0, 0]

    def run(me: int) -> None:
        together.wait()
        while count := dispatch_batch(engine, redis):
            counts[me] += count

    threads = [Thread(target=run, args=(me,)) for me in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert statuses(engine, queue_id) == [JobStatus.QUEUED]
    assert set(in_redis(redis, queue_id)) == ids
    assert all(counts)  # both really took part


def test_a_dispatcher_skips_jobs_another_one_has_locked(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs
) -> None:
    [locked] = add_jobs(engine, queue_id)
    [free] = add_jobs(engine, queue_id)
    with engine.begin() as other:
        other.execute(select(Job.id).where(Job.id == UUID(locked)).with_for_update())
        dispatch_batch(engine, redis)  # would hang here if it waited
        assert in_redis(redis, queue_id) == [free]
    dispatch_batch(engine, redis)
    assert in_redis(redis, queue_id) == [locked, free]


def test_the_sweep_recovers_when_redis_returns(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs, output: io.StringIO
) -> None:
    pool = redis.connection_pool
    port = pool.connection_kwargs["port"]
    pool.connection_kwargs["port"] = 1
    ids = add_jobs(engine, queue_id)
    dispatcher = Loop({"Dispatch": lambda: dispatch_batch(engine, redis)}, interval=0.05)
    thread = Thread(target=dispatcher.run, daemon=True)
    thread.start()
    try:
        eventually(lambda: "Dispatch failed" in output.getvalue())
        time.sleep(0.5)
        assert statuses(engine, queue_id) == [JobStatus.PENDING]
        pool.connection_kwargs["port"] = port
        pool.reset()
        eventually(lambda: "Dispatch works again" in output.getvalue())
    finally:
        dispatcher.stop()
        thread.join(10)
    assert not thread.is_alive()
    assert statuses(engine, queue_id) == [JobStatus.QUEUED]
    assert set(in_redis(redis, queue_id)) == ids


def test_the_scheduler_process_picks_up_missed_jobs(
    engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs
) -> None:
    process = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"])
    try:
        for _ in range(2):  # the second one can only come from a later sweep
            ids = add_jobs(engine, queue_id)
            eventually(lambda: statuses(engine, queue_id) == [JobStatus.QUEUED])
            assert ids <= set(in_redis(redis, queue_id))
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(10)
