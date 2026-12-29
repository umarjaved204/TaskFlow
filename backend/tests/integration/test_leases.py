import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import UUID

import pytest
from redis import Redis
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.exc import OperationalError

from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.db.models import Job, JobAttempt, Worker
from taskflow.domain.states import JobStatus
from taskflow.engine import claim as claim_module
from taskflow.engine.claim import Claim, renew
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import RELEASED, Outcome, finish
from taskflow.worker import lease as lease_module
from taskflow.worker import slot as slot_module
from taskflow.worker.child import Child
from taskflow.worker.lease import Heartbeat
from taskflow.worker.slot import Slot
from taskflow.worker.supervisor import Supervisor

type AddJobs = Callable[..., set[str]]
type NewJob = Callable[..., UUID]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(Path(__file__).parents[1] / "handlers")
    monkeypatch.setattr(lease_module, "RENEW_SECONDS", 0.2)
    monkeypatch.setattr(lease_module, "RETRY_SECONDS", 0.2)
    monkeypatch.setattr(slot_module, "RETRY_SECONDS", 0.2)


@pytest.fixture
def redis() -> Iterator[Redis]:
    """Like a worker's client: it waits for longer than a pop does."""
    redis = connect_redis(Settings(), socket_timeout=ready.POP_SECONDS + 5)
    yield redis
    redis.close()


@pytest.fixture
def slot_engine(worker_settings: Settings) -> Iterator[Engine]:
    """Has a single connection, so a test can take it."""
    engine = connect_postgres(worker_settings, pool_size=1)
    yield engine
    engine.dispose()


@pytest.fixture
def slot(
    engine: Engine, worker_engine: Engine, slot_engine: Engine, redis: Redis, worker_id: UUID
) -> Iterator[Slot]:
    """A slot with a child that is ready, and a running heartbeat."""
    child = Child(["sample_handlers"], worker_id)
    while not child.wait_until_ready():
        pass
    heartbeat = Heartbeat(worker_engine)
    thread = Thread(target=heartbeat.run, daemon=True)
    thread.start()
    yield Slot(slot_engine, redis, worker_id, child, heartbeat)
    heartbeat.stop()
    thread.join(10)
    child.kill()
    assert not thread.is_alive()


@pytest.fixture
def new_job(engine: Engine, redis: Redis, queue_id: UUID, add_jobs: AddJobs) -> NewJob:
    """A function that puts a job in Redis, ready to be popped."""

    def add(task: str, payload: object = None) -> UUID:
        job_id = UUID(add_jobs(engine, queue_id).pop())
        with engine.begin() as connection:
            connection.execute(
                update(Job).where(Job.id == job_id).values(task=task, payload=payload)
            )
        while dispatch_batch(engine, redis):
            pass
        return job_id

    return add


def get(engine: Engine, job_id: UUID) -> Any:
    """The job, and whether its lease is still valid by the database's clock."""
    with engine.connect() as connection:
        query = select(Job.__table__, (Job.lease_expires_at > func.now()).label("leased"))
        return connection.execute(query.where(Job.id == job_id)).one()


def eventually(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not check():
        assert time.monotonic() < deadline, "it did not happen within 20 seconds"
        time.sleep(0.05)


@pytest.mark.parametrize("connections", ["free", "all in use"])
def test_a_job_longer_than_its_lease_keeps_it(
    engine: Engine,
    slot_engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    monkeypatch: pytest.MonkeyPatch,
    connections: str,
) -> None:
    monkeypatch.setattr(claim_module, "LEASE", timedelta(seconds=1.5))
    job_id = new_job("sleep", 4)
    runner = Thread(target=slot.run_next, args=([queue_id],))
    runner.start()
    eventually(lambda: get(engine, job_id).status == "running")
    taken = slot_engine.connect() if connections == "all in use" else None
    until = time.monotonic() + 3  # twice the lease
    while time.monotonic() < until:
        job = get(engine, job_id)
        assert (job.status, job.leased) == ("running", True)
        time.sleep(0.05)
    if taken is not None:
        taken.close()
    runner.join(15)
    assert (get(engine, job_id).status, get(engine, job_id).attempt) == ("completed", 1)


def test_a_renewal_that_changes_no_row_stops_the_job(
    engine: Engine, slot: Slot, queue_id: UUID, new_job: NewJob
) -> None:
    job_id = new_job("sleep", 5)

    def take_over() -> None:
        eventually(lambda: get(engine, job_id).status == "running")
        with engine.begin() as connection:
            connection.execute(update(Job).where(Job.id == job_id).values(attempt=2))

    other = Thread(target=take_over)
    other.start()
    started = time.monotonic()
    finished = slot.run_next([queue_id])
    assert time.monotonic() - started < 4  # stopped, not waited for
    other.join()
    assert finished is not None
    assert finished[1] is None
    job = get(engine, job_id)
    assert (job.status, job.attempt, job.result) == ("running", 2, None)

    next_id = new_job("echo")  # the slot starts a new child and carries on
    eventually(lambda: slot.run_next([queue_id]) is not None)
    assert get(engine, next_id).status == "completed"


def test_a_cancel_request_stops_the_handler_and_the_slot_carries_on(
    engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    job_id = new_job("busy")

    def request() -> None:
        eventually(lambda: get(engine, job_id).status == "running")
        with engine.begin() as connection:
            connection.execute(
                update(Job).where(Job.id == job_id).values(cancel_requested_at=func.now())
            )

    other = Thread(target=request)
    other.start()
    finished = slot.run_next([queue_id])
    other.join()
    assert finished is not None
    assert finished[1] == RELEASED  # stopped, not left to run into its timeout
    job = get(engine, job_id)
    assert (job.status, job.failure_count, job.lease_expires_at) == ("cancelled", 0, None)
    assert "Job cancelled" in caplog.messages

    next_id = new_job("echo")
    eventually(lambda: slot.run_next([queue_id]) is not None)
    assert get(engine, next_id).status == "completed"


def test_late_news_about_a_finished_job_does_not_stop_the_next_one(
    engine: Engine,
    worker_engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = new_job("sleep", 0.6), new_job("sleep", 2)
    told: list[tuple[set[UUID], str]] = []

    def late_then_normal(engine: Engine, claims: Sequence[Claim]) -> dict[tuple[UUID, int], bool]:
        if told:
            return renew(worker_engine, claims)
        eventually(lambda: get(engine, second).status == "running")
        told.append(({c.job_id for c in claims}, get(engine, first).status))
        return {}

    monkeypatch.setattr(lease_module, "renew", late_then_normal)
    outcomes = [slot.run_next([queue_id]) for _ in range(2)]
    assert told == [({first}, "completed")]  # it was about the first job, and came too late
    assert [outcome for finished in outcomes if finished for outcome in finished[1:]] == [
        Outcome("slept"),
        Outcome("slept"),
    ]
    assert get(engine, second).status == "completed"


def test_the_child_is_killed_on_time_when_the_renewal_thread_is_stuck(
    engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lease_module, "HOLD_SECONDS", 2)
    release = Event()
    monkeypatch.setattr(lease_module, "renew", lambda *_: release.wait(30) and {})
    job_id = new_job("busy")
    started = time.monotonic()
    try:
        finished = slot.run_next([queue_id])
        assert 2 <= time.monotonic() - started < 3.5
    finally:
        release.set()
    assert finished is not None
    assert finished[1] is None
    assert get(engine, job_id).status == "running"


def test_a_delayed_renewal_reply_does_not_extend_the_deadline(
    slot: Slot, queue_id: UUID, new_job: NewJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lease_module, "HOLD_SECONDS", 2)
    release = Event()
    replies: list[float] = []

    def slow_once(engine: Engine, claims: Sequence[Claim]) -> dict[tuple[UUID, int], bool]:
        if replies:
            release.wait(30)
            return {}
        renewed = renew(engine, claims)
        time.sleep(1.5)
        replies.append(time.monotonic())
        return renewed

    monkeypatch.setattr(lease_module, "renew", slow_once)
    new_job("busy")
    started = time.monotonic()
    try:
        finished = slot.run_next([queue_id])
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert finished is not None
    assert finished[1] is None
    assert len(replies) == 1
    # Sent after about 0.2 s, so about 2.2 s. Counted from the reply it would be 3.7 s.
    assert 2.1 <= elapsed < 3.3


def unreachable(*_: object) -> Any:
    raise OperationalError("", None, Exception("gone"))


def test_an_outcome_is_recorded_once_postgres_is_back(
    engine: Engine,
    worker_engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def fails_twice(engine: Engine, claim: Claim, outcome: Outcome) -> JobStatus | None:
        calls.append(1)
        return finish(worker_engine, claim, outcome) if len(calls) > 2 else unreachable()

    monkeypatch.setattr(slot_module, "finish", fails_twice)
    job_id = new_job("echo")
    assert slot.run_next([queue_id]) is not None
    assert len(calls) == 3
    assert get(engine, job_id).status == "completed"


def test_recording_an_outcome_is_given_up_at_the_deadline(
    engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lease_module, "HOLD_SECONDS", 1.5)
    monkeypatch.setattr(lease_module, "renew", unreachable)
    monkeypatch.setattr(slot_module, "finish", unreachable)
    job_id = new_job("echo")
    started = time.monotonic()
    slot.run_next([queue_id])
    assert 1.5 <= time.monotonic() - started < 3
    assert get(engine, job_id).status == "running"


@pytest.fixture
def supervisor(
    engine: Engine, redis: Redis, worker_settings: Settings
) -> Iterator[tuple[Supervisor, Thread]]:
    """A whole worker in this process, with no jobs but this test's."""
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))
    redis.flushdb()
    with running_supervisor(worker_settings, redis, shutdown_seconds=60) as running:
        yield running


@contextmanager
def running_supervisor(
    settings: Settings, redis: Redis, shutdown_seconds: float
) -> Iterator[tuple[Supervisor, Thread]]:
    slots, heartbeat = (
        connect_postgres(settings, pool_size=size, time_limits=True) for size in (3, 1)
    )
    supervisor = Supervisor(
        slots,
        heartbeat,
        redis,
        modules=["sample_handlers"],
        slots=2,
        shutdown_seconds=shutdown_seconds,
    )
    thread = Thread(target=supervisor.run, daemon=True)
    thread.start()
    yield supervisor, thread
    supervisor.stop()
    thread.join(20)
    assert not thread.is_alive()
    slots.dispose()
    heartbeat.dispose()


def test_leases_are_renewed_while_the_sign_of_life_cannot_be_saved(
    engine: Engine,
    redis: Redis,
    supervisor: tuple[Supervisor, Thread],
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(claim_module, "LEASE", timedelta(seconds=1.5))

    def last_seen() -> Any:
        with engine.connect() as connection:
            return connection.scalar(select(Worker.last_seen_at))

    eventually(lambda: last_seen() is not None)  # it has registered
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE workers ADD CONSTRAINT b CHECK (false) NOT VALID"))
    try:
        [added] = add_jobs(engine, new_queue())
        job_id = UUID(added)
        with engine.begin() as connection:
            connection.execute(update(Job).values(task="sleep", payload=4))
        dispatch_batch(engine, redis)
        eventually(lambda: get(engine, job_id).status == "running")
        before = last_seen()
        while (job := get(engine, job_id)).status == "running":
            assert job.leased
            time.sleep(0.05)
        assert (job.status, job.attempt) == ("completed", 1)
        assert last_seen() == before
        assert "Could not report the worker's status" in caplog.text
        assert "Could not renew the leases" not in caplog.text
    finally:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE workers DROP CONSTRAINT b"))


def test_stopping_lets_a_job_longer_than_its_lease_finish(
    engine: Engine,
    redis: Redis,
    supervisor: tuple[Supervisor, Thread],
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(claim_module, "LEASE", timedelta(seconds=1.5))
    queue_id = new_queue()
    [running] = add_jobs(engine, queue_id)
    with engine.begin() as connection:
        connection.execute(update(Job).values(task="sleep", payload=6))
    dispatch_batch(engine, redis)
    eventually(lambda: get(engine, UUID(running)).status == "running")

    supervisor[0].stop()
    time.sleep(2.5)  # longer than a pop, so no slot is waiting for work any more
    [waiting] = add_jobs(engine, queue_id)
    dispatch_batch(engine, redis)
    taken = [supervisor[0]._engine.connect() for _ in range(3)]  # all but the heartbeat's
    until = time.monotonic() + 1.7  # longer than the lease
    while time.monotonic() < until:
        assert get(engine, UUID(running)).leased
        time.sleep(0.05)
    for connection in taken:
        connection.close()
    while (job := get(engine, UUID(running))).status == "running":
        assert job.leased
        time.sleep(0.05)
    assert job.result == "slept"
    supervisor[1].join(10)
    assert not supervisor[1].is_alive()
    assert get(engine, UUID(waiting)).status == "queued"
    assert redis.zcard(ready.key(queue_id)) == 1
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(JobAttempt)) == 1


def test_a_job_longer_than_the_shutdown_deadline_is_completed_by_another_worker(
    engine: Engine,
    redis: Redis,
    worker_settings: Settings,
    supervisor: tuple[Supervisor, Thread],
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
) -> None:
    supervisor[0]._shutdown_seconds = 2
    queue_id = new_queue()
    long, short = (UUID(add_jobs(engine, queue_id).pop()) for _ in range(2))
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == long).values(task="hang_once"))
        connection.execute(update(Job).where(Job.id == short).values(task="sleep", payload=1))
    dispatch_batch(engine, redis)
    eventually(lambda: {get(engine, job).status for job in (long, short)} == {"running"})

    started = time.monotonic()
    supervisor[0].stop()
    time.sleep(1)
    supervisor[0].stop()  # a second signal does not start the time again
    supervisor[1].join(20)
    assert not supervisor[1].is_alive()
    assert 2 <= time.monotonic() - started < 5
    assert get(engine, short).status == "completed"  # it ended before the deadline
    released = get(engine, long)
    assert (released.status, released.attempt, released.failure_count) == ("pending", 1, 0)

    dispatch_batch(engine, redis)
    with running_supervisor(worker_settings, redis, shutdown_seconds=60):
        eventually(lambda: get(engine, long).status == "completed")
    job = get(engine, long)
    assert (job.result, job.attempt, job.failure_count) == (2, 2, 0)
    with engine.connect() as connection:
        query = select(JobAttempt.outcome).where(JobAttempt.job_id == long)
        assert connection.scalars(query.order_by(JobAttempt.attempt)).all() == [
            "released",
            "completed",
        ]


def test_a_release_is_recorded_once_postgres_is_back(
    engine: Engine,
    worker_engine: Engine,
    slot: Slot,
    queue_id: UUID,
    new_job: NewJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Outcome] = []

    def fails_twice(engine: Engine, claim: Claim, outcome: Outcome) -> JobStatus | None:
        calls.append(outcome)
        return finish(worker_engine, claim, outcome) if len(calls) > 2 else unreachable()

    monkeypatch.setattr(slot_module, "finish", fails_twice)
    slot._must_release = lambda: True
    job_id = new_job("sleep", 20)
    assert slot.run_next([queue_id]) is not None
    assert calls == [RELEASED] * 3
    assert get(engine, job_id).status == "pending"


def test_the_same_worker_carries_on_after_redis_was_away(
    engine: Engine,
    redis: Redis,
    supervisor: tuple[Supervisor, Thread],
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
    caplog: pytest.LogCaptureFixture,
) -> None:
    queue_id = new_queue()
    pool = redis.connection_pool
    port = pool.connection_kwargs["port"]
    pool.connection_kwargs["port"] = 1  # nothing listens there
    pool.disconnect()
    eventually(lambda: "Redis is not reachable" in caplog.text)
    pool.connection_kwargs["port"] = port
    pool.reset()

    [job_id] = add_jobs(engine, queue_id)
    with connect_redis(Settings()) as dispatcher:
        dispatch_batch(engine, dispatcher)
    eventually(lambda: get(engine, UUID(job_id)).status == "failed")  # its task is unknown
    assert supervisor[1].is_alive()
