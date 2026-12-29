import time
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from uuid import UUID

import pytest
from redis import Redis
from sqlalchemy import Engine, create_engine, func, select, text, update

from taskflow.broker import ready
from taskflow.broker.ready import Popped
from taskflow.config import Settings
from taskflow.connections import connect_redis
from taskflow.db.models import Job, JobAttempt, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.worker import slot as slot_module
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


def idle_slot(engine: Engine, redis: Redis, worker_id: UUID) -> Slot:
    """A slot that only claims jobs. Its child is never started."""
    return Slot(engine, redis, worker_id, Child([], worker_id), Heartbeat(engine))


def dispatch_all(engine: Engine, redis: Redis) -> None:
    while dispatch_batch(engine, redis):
        pass


def test_eight_slots_run_each_job_once_although_every_id_comes_back(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = add_jobs(engine, queue_id, 500)
    dispatch_all(engine, redis)
    pops: Counter[str] = Counter()
    lock = Lock()
    pop = ready.pop

    def pop_and_add_back_once(redis: Redis, queue_ids: list[UUID]) -> Popped | None:
        popped = pop(redis, queue_ids)
        if popped is not None:
            with lock:
                pops[str(popped.job_id)] += 1
                first = pops[str(popped.job_id)] == 1
            if first:
                ready.put_back(redis, popped)
        return popped

    monkeypatch.setattr(ready, "pop", pop_and_add_back_once)
    claimed: list[str] = []

    def run() -> None:
        slot = idle_slot(worker_engine, redis, worker_id)
        while pops.total() < 1000:
            job = slot.next_job([queue_id])
            if job is not None:
                claimed.append(str(job.claim.job_id))

    threads = [Thread(target=run, daemon=True) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(40)
        assert not thread.is_alive()
    assert pops == dict.fromkeys(ids, 2)  # every job really was offered twice
    assert Counter(claimed) == dict.fromkeys(ids, 1)
    with engine.connect() as connection:
        recorded = connection.scalar(
            select(func.count())
            .select_from(JobAttempt)
            .join(Job, Job.id == JobAttempt.job_id)
            .where(Job.queue_id == queue_id)
        )
    assert recorded == 500


def test_a_busy_queue_cannot_starve_the_others(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    worker_id: UUID,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
) -> None:
    queues = sorted(new_queue() for _ in range(3))
    for busy in queues:  # wherever it comes in the order
        owner = {job: queue for queue in queues for job in add_jobs(engine, queue, 1)}
        owner |= dict.fromkeys(add_jobs(engine, busy, 10), busy)
        dispatch_all(engine, redis)
        slot = idle_slot(worker_engine, redis, worker_id)
        claims = [slot.next_job(queues) for _ in range(len(owner))]
        served = [owner[str(job.claim.job_id)] for job in claims if job is not None]
        assert len(served) == len(owner)
        assert set(served[:3]) == set(queues)  # one turn each, then only the busy one is left


def test_ten_jobs_get_through_beside_a_thousand(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    worker_id: UUID,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
) -> None:
    large, small = new_queue(), new_queue()
    add_jobs(engine, large, 1000)
    ids = add_jobs(engine, small, 10)  # younger than all of those
    dispatch_all(engine, redis)
    slot = idle_slot(worker_engine, redis, worker_id)
    claims = [slot.next_job([large, small]) for _ in range(20)]
    assert ids <= {str(lease.claim.job_id) for lease in claims if lease is not None}


def test_rotation_survives_queues_coming_and_going(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    worker_id: UUID,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
) -> None:
    first, second, third = sorted(new_queue() for _ in range(3))
    [job_1], [job_2], [job_3] = (add_jobs(engine, queue) for queue in (first, second, third))
    dispatch_all(engine, redis)
    slot = idle_slot(worker_engine, redis, worker_id)
    # The queue it served last is gone from the second list, and a new one is there.
    served = [slot.next_job(queues) for queues in ([second], [first, third], [first, third])]
    assert [str(job.claim.job_id) for job in served if job is not None] == [job_2, job_3, job_1]


def set_paused(engine: Engine, queue_id: UUID, paused: bool) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Queue)
            .where(Queue.id == queue_id)
            .values(paused_at=func.now() if paused else None)
        )


def test_a_job_refused_before_its_queued_mark_lands_runs_once_later(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch_all(engine, redis)  # jobs left by other tests
    [job_id] = add_jobs(engine, queue_id)
    push = ready.push
    refused: list[object] = []
    slot = idle_slot(worker_engine, redis, worker_id)
    popper = Thread(target=lambda: refused.append(slot.next_job([queue_id])))

    def push_then_pause_and_pop(*args: Any) -> int:
        """The ID is in Redis, and the dispatcher has not marked the job yet."""
        added = push(*args)
        set_paused(engine, queue_id, True)
        popper.start()
        waiting = text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        deadline = time.monotonic() + 10
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            while popper.is_alive() and not connection.scalar(waiting):
                assert time.monotonic() < deadline
                time.sleep(0.02)
        return added

    def job() -> tuple[Any, ...]:
        with engine.connect() as connection:
            query = select(Job.status, Job.attempt).where(Job.id == UUID(job_id))
            return tuple(connection.execute(query).one())

    with monkeypatch.context() as patch:
        patch.setattr(ready, "push", push_then_pause_and_pop)
        assert dispatch_batch(engine, redis) == 1
    popper.join(10)
    assert refused == [None]
    assert job() == (JobStatus.PENDING, 0)  # not queued, because its only ID is gone
    assert redis.zcard(ready.key(queue_id)) == 0

    set_paused(engine, queue_id, False)
    dispatch_all(engine, redis)
    lease = idle_slot(worker_engine, redis, worker_id).next_job([queue_id])
    assert lease is not None
    assert str(lease.claim.job_id) == job_id
    assert job() == (JobStatus.RUNNING, 1)
    assert redis.zcard(ready.key(queue_id)) == 0


def test_with_every_queue_skipped_the_slot_sleeps_and_leaves_redis_alone(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    worker_id: UUID,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queues = [new_queue(), new_queue()]
    for queue in queues:
        add_jobs(engine, queue, 5)
    dispatch_all(engine, redis)
    for queue in queues:
        set_paused(engine, queue, True)
    slot = idle_slot(worker_engine, redis, worker_id)
    assert [slot.next_job(queues) for _ in queues] == [None, None]  # one refusal each

    def no_pop(*_: object) -> None:
        raise AssertionError("it asked Redis")

    with monkeypatch.context() as patch:
        patch.setattr(ready, "pop", no_pop)
        started, cpu = time.monotonic(), time.thread_time()
        assert slot.next_job(queues) is None
        assert time.monotonic() - started > 0.5
        assert time.thread_time() - cpu < 0.1
    # It tries again after that. A queue that is not skipped is served meanwhile.
    ready_queue = new_queue()
    [job_id] = add_jobs(engine, ready_queue)
    dispatch_all(engine, redis)
    slot.next_job(queues)
    lease = slot.next_job([*queues, ready_queue])
    while lease is None:
        lease = slot.next_job([*queues, ready_queue])
    assert str(lease.claim.job_id) == job_id


@pytest.mark.parametrize("reason", ["paused", "full"])
def test_a_queue_that_refuses_with_1000_ids_causes_no_hot_loop(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    reason: str,
) -> None:
    add_jobs(engine, queue_id, 1000)
    dispatch_all(engine, redis)
    if reason == "paused":
        set_paused(engine, queue_id, True)
    else:
        assert claim(worker_engine, worker_id, UUID(add_jobs(engine, queue_id).pop())) is not None
        with engine.begin() as connection:  # the 1,000 were dispatched before there was a limit
            connection.execute(
                update(Queue).where(Queue.id == queue_id).values(concurrency_limit=1)
            )
    skip_until: dict[UUID, float] = {}
    deadline = time.monotonic() + 4

    def run() -> None:
        slot = Slot(
            worker_engine,
            redis,
            worker_id,
            Child([], worker_id),
            Heartbeat(worker_engine),
            skip_until=skip_until,
        )
        while time.monotonic() < deadline:
            assert slot.next_job([queue_id]) is None

    threads = [Thread(target=run, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
        assert not thread.is_alive()
    refusals = 1000 - redis.zcard(ready.key(queue_id))
    with engine.connect() as connection:
        query = select(func.count()).where(Job.queue_id == queue_id, Job.status == "pending")
        assert connection.scalar(query) == refusals  # each refused job was parked
    # At most one for each slot in every 0.75 s or more: at 0, 0.75, 1.5, 2.25, 3 and 3.75 s.
    assert 4 <= refusals <= 4 * 6


def test_a_database_error_puts_the_id_back_in_its_place(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    add_jobs(engine, queue_id, 1)
    add_jobs(engine, queue_id, 1)
    dispatch_all(engine, redis)
    before = redis.zrange(ready.key(queue_id), 0, -1, withscores=True)
    # Nothing listens on port 1.
    broken = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/x")
    started = time.monotonic()
    assert idle_slot(broken, redis, worker_id).next_job([queue_id]) is None
    assert time.monotonic() - started >= slot_module.PAUSE_SECONDS
    assert redis.zrange(ready.key(queue_id), 0, -1, withscores=True) == before

    assert idle_slot(worker_engine, redis, worker_id).next_job([queue_id]) is not None


def test_an_empty_queue_gives_nothing(
    engine: Engine, worker_engine: Engine, redis: Redis, queue_id: UUID, worker_id: UUID
) -> None:
    assert idle_slot(worker_engine, redis, worker_id).next_job([queue_id]) is None


def test_no_job_is_claimed_until_the_child_is_ready(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(Path(__file__).parents[1] / "handlers")
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:  # needs nearly all of its timeout
        connection.execute(
            update(Job).where(Job.id == job_id).values(task="sleep", payload=1.5, timeout_seconds=2)
        )
    dispatch_all(engine, redis)
    child = Child(
        ["slow_import", "sample_handlers"], worker_id
    )  # takes 3 s, longer than the job may run
    slot = Slot(worker_engine, redis, worker_id, child, Heartbeat(worker_engine))
    try:
        assert slot.run_next([queue_id]) is None
        with engine.connect() as connection:
            status = connection.scalar(select(Job.status).where(Job.id == job_id))
        assert status == JobStatus.QUEUED
        finished = None
        deadline = time.monotonic() + 30
        while finished is None:
            assert time.monotonic() < deadline
            finished = slot.run_next([queue_id])
        job, outcome = finished
        assert outcome is not None
        assert (job.job_id, outcome.result, outcome.error_type) == (job_id, "slept", None)
        with engine.connect() as connection:
            stored = connection.execute(select(Job.status, Job.result).where(Job.id == job_id))
            assert stored.one() == (JobStatus.COMPLETED, "slept")
    finally:
        child.kill()


def test_an_id_popped_as_shutdown_begins_goes_back_to_redis(
    engine: Engine,
    worker_engine: Engine,
    redis: Redis,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    [job_id] = add_jobs(engine, queue_id)
    dispatch_all(engine, redis)
    before = redis.zrange(ready.key(queue_id), 0, -1, withscores=True)
    slot = Slot(
        worker_engine,
        redis,
        worker_id,
        Child([], worker_id),
        Heartbeat(worker_engine),
        is_stopping=lambda: True,
    )
    assert slot.next_job([queue_id]) is None
    assert redis.zrange(ready.key(queue_id), 0, -1, withscores=True) == before
    with engine.connect() as connection:
        job = connection.execute(select(Job.status, Job.attempt).where(Job.id == UUID(job_id)))
        assert job.one() == (JobStatus.QUEUED, 0)
        attempts = select(func.count()).where(JobAttempt.job_id == UUID(job_id))
        assert connection.scalar(attempts) == 0
