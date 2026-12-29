import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import UUID

import pytest
from redis import Redis, RedisError
from sqlalchemy import Engine, func, select, update

from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_redis
from taskflow.db.models import Job, JobAttempt, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine import reconcile as reconcile_module
from taskflow.engine.claim import claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import Outcome, finish
from taskflow.engine.promote import promote_batch
from taskflow.engine.reconcile import reconcile
from taskflow.worker.child import Child
from taskflow.worker.lease import Heartbeat
from taskflow.worker.slot import Slot

type AddJobs = Callable[..., set[str]]


@pytest.fixture
def redis() -> Iterator[Redis]:
    """Like a worker's client: it waits for longer than a pop does."""
    redis = connect_redis(Settings(), socket_timeout=ready.POP_SECONDS + 5)
    yield redis
    redis.close()


@pytest.fixture
def queued(engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs) -> Callable[..., Any]:
    """A function that adds jobs that have been dispatched, and returns their IDs."""
    with engine.begin() as connection:  # leave no other queued jobs, so that counts are exact
        connection.execute(
            update(Job)
            .where(Job.status.in_([JobStatus.PENDING, JobStatus.QUEUED]))
            .values(status=JobStatus.COMPLETED, finished_at=func.now())
        )

    def add(count: int = 1, **values: object) -> set[str]:
        ids = add_jobs(engine, queue_id, count)
        if values:
            with engine.begin() as connection:
                connection.execute(update(Job).where(Job.queue_id == queue_id).values(**values))
        while dispatch_batch(engine, redis):
            pass
        return ids

    return add


def in_redis(redis: Redis, queue_id: UUID) -> list[tuple[str, float]]:
    found: Any = redis.zrange(ready.key(queue_id), 0, -1, withscores=True)
    return [(member.decode(), score) for member, score in found]


def attempts_per_job(engine: Engine, queue_id: UUID) -> Counter[str]:
    with engine.connect() as connection:
        query = select(JobAttempt.job_id).join(Job).where(Job.queue_id == queue_id)
        return Counter(str(job_id) for job_id in connection.scalars(query))


def test_only_missing_ids_are_added_and_all_keep_their_place(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    queued: Callable[..., set[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reconcile_module, "PAGE_SIZE", 10)
    queued(25)
    before = in_redis(redis, queue_id)
    assert reconcile(engine, redis) == 0
    assert in_redis(redis, queue_id) == before
    redis.zrem(ready.key(queue_id), before[3][0], before[24][0])
    assert reconcile(engine, redis) == 2
    assert in_redis(redis, queue_id) == before


def test_after_redis_is_emptied_every_queued_job_runs_once(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    queued: Callable[..., set[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = queued(1000, task="echo")
    redis.flushdb()
    assert reconcile(engine, redis) == 1000

    monkeypatch.syspath_prepend(Path(__file__).parents[1] / "handlers")
    done: list[str] = []
    deadline = time.monotonic() + 60

    def run() -> None:
        child = Child(["sample_handlers"], worker_id)
        slot = Slot(engine, redis, worker_id, child, Heartbeat(engine))
        while len(done) < 1000 and time.monotonic() < deadline:
            ran = slot.run_next([queue_id])
            if ran is not None:
                done.append(str(ran[0].job_id))
        child.kill()

    threads = [Thread(target=run, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(70)
        assert not thread.is_alive()
    assert Counter(done) == dict.fromkeys(ids, 1)
    assert attempts_per_job(engine, queue_id) == dict.fromkeys(ids, 1)
    with engine.connect() as connection:
        statuses = connection.scalars(select(Job.status).where(Job.queue_id == queue_id)).all()
    assert Counter(statuses) == {JobStatus.COMPLETED: 1000}


def test_a_worker_dying_between_the_pop_and_the_claim_loses_nothing(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    queued: Callable[..., set[str]],
) -> None:
    [job_id] = queued()
    script = """
import os, sys
from uuid import UUID
from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_redis

redis = connect_redis(Settings(), socket_timeout=ready.POP_SECONDS + 5)
assert ready.pop(redis, [UUID(sys.argv[1])])
os._exit(9)
"""
    died = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script, str(queue_id)], timeout=30, check=False
    )
    assert died.returncode == 9
    assert in_redis(redis, queue_id) == []  # the only ID is gone
    assert reconcile(engine, redis) == 1
    popped = ready.pop(redis, [queue_id])
    assert popped is not None
    assert str(popped.job_id) == job_id
    assert claim(engine, worker_id, popped.job_id) is not None


def test_reconciling_while_eight_slots_work_runs_nothing_twice(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    queued: Callable[..., set[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = queued(500)
    push, pop = ready.push, ready.pop
    pops: list[UUID] = []
    finished = Event()

    def push_late(*args: Any) -> int:
        time.sleep(0.1)  # by now, many of these jobs have been claimed
        return push(*args)

    def count_pops(*args: Any) -> ready.Popped | None:
        popped = pop(*args)
        if popped is not None:
            pops.append(popped.job_id)
        return popped

    monkeypatch.setattr(ready, "push", push_late)
    monkeypatch.setattr(ready, "pop", count_pops)

    def keep_reconciling() -> None:
        while not finished.is_set():
            reconcile(engine, redis)

    def work() -> None:
        slot = Slot(engine, redis, worker_id, Child([], worker_id), Heartbeat(engine))
        # A pop that finds nothing waits 2 s, so by then no outdated ID is left either.
        while redis.zcard(ready.key(queue_id)) or not finished.is_set():
            slot.next_job([queue_id])

    reconciler = Thread(target=keep_reconciling, daemon=True)
    threads = [Thread(target=work, daemon=True) for _ in range(8)]
    for thread in [*threads, reconciler]:
        thread.start()
    deadline = time.monotonic() + 40
    while attempts_per_job(engine, queue_id).total() < 500:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    finished.set()
    for thread in [reconciler, *threads]:
        thread.join(20)
        assert not thread.is_alive()
    assert len(pops) > 500  # outdated IDs really were offered
    assert attempts_per_job(engine, queue_id) == dict.fromkeys(ids, 1)


def test_an_outdated_id_does_not_cut_a_backoff_short(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    queued: Callable[..., set[str]],
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Queue).where(Queue.id == queue_id).values(retry_initial_delay_seconds=60)
        )
    [job] = queued(max_retries=1)
    [outdated] = in_redis(redis, queue_id)
    mine = claim(engine, worker_id, UUID(job))
    assert mine is not None
    assert finish(engine, mine, Outcome(error_type="E")) == "retrying"

    slot = Slot(engine, redis, worker_id, Child([], worker_id), Heartbeat(engine))
    assert in_redis(redis, queue_id) == [outdated]
    assert slot.next_job([queue_id]) is None  # popped it, but could not claim the job
    assert in_redis(redis, queue_id) == []
    assert reconcile(engine, redis) == 0  # nor does the reconciler bring it back

    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == UUID(job))
            .values(ready_at=func.now() - timedelta(seconds=1))
        )
    promote_batch(engine)
    dispatch_batch(engine, redis)
    lease = slot.next_job([queue_id])
    assert lease is not None
    assert lease.claim.attempt == 2


def test_reconciling_works_again_once_redis_is_back(
    engine: Engine, redis: Redis, queued: Callable[..., set[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    queued(3)
    redis.flushdb()
    with monkeypatch.context() as patch:
        patch.setenv("TASKFLOW_REDIS_URL", "redis://127.0.0.1:1/0")
        with pytest.raises(RedisError):
            reconcile(engine, connect_redis(Settings()))
    assert reconcile(engine, redis) == 3


def test_the_scheduler_process_puts_missing_ids_back(
    engine: Engine,
    redis: Redis,
    queue_id: UUID,
    queued: Callable[..., set[str]],
    tmp_path: Path,
) -> None:
    ids = queued(3)
    redis.flushdb()
    path = tmp_path / "scheduler.log"
    with path.open("wb") as stream:
        process = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"], stderr=stream)
    try:
        deadline = time.monotonic() + 20
        # It logs just after the push, so do not stop it as soon as the IDs are there.
        while '"count": 3' not in path.read_text():
            assert time.monotonic() < deadline, path.read_text()
            time.sleep(0.05)
    finally:
        process.terminate()
        process.wait(10)
    assert {job_id for job_id, _ in in_redis(redis, queue_id)} == ids
