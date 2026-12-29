"""What the workers report about themselves, and the states worked out from it."""

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from threading import Thread
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from redis import Redis
from sqlalchemy import Engine, delete, func, select, text, update
from sqlalchemy.orm import Session

from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.db.models import Job, Worker
from taskflow.engine.claim import claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.services.workers import list_workers
from taskflow.worker import lease as lease_module
from taskflow.worker.supervisor import Supervisor

type AddJobs = Callable[..., set[str]]

HANDLERS = Path(__file__).parents[1] / "handlers"


@pytest.fixture(autouse=True)
def no_workers(engine: Engine, redis: Redis) -> None:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))
    redis.flushdb()


@pytest.fixture
def supervisor(
    monkeypatch: pytest.MonkeyPatch, worker_settings: Settings
) -> Iterator[tuple[Supervisor, Thread]]:
    """A whole worker with two slots in this process, that reports every 0.2 s."""
    monkeypatch.syspath_prepend(HANDLERS)
    monkeypatch.setattr(lease_module, "RENEW_SECONDS", 0.2)
    slots, heartbeat = (
        connect_postgres(worker_settings, pool_size=size, time_limits=True) for size in (3, 1)
    )
    redis = connect_redis(Settings(), socket_timeout=ready.POP_SECONDS + 5)
    supervisor = Supervisor(
        slots, heartbeat, redis, modules=["sample_handlers"], slots=2, shutdown_seconds=60
    )
    thread = Thread(target=supervisor.run, daemon=True)
    thread.start()
    yield supervisor, thread
    supervisor.stop()
    thread.join(20)
    assert not thread.is_alive()
    slots.dispose()
    heartbeat.dispose()
    redis.close()


def workers(engine: Engine) -> list[Any]:
    with Session(engine) as session:
        return list(list_workers(session))


def summary(engine: Engine) -> list[tuple[str, int, int]]:
    return [(worker.state, worker.busy, worker.slots) for worker in workers(engine)]


def eventually(check: Callable[[], bool], seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, f"it did not happen within {seconds} seconds"
        time.sleep(0.05)


@pytest.mark.parametrize(
    ("silent", "stopping", "stopped", "state"),
    [
        (0, False, False, "active"),
        (25, False, False, "active"),
        (35, False, False, "dead"),
        (0, True, False, "draining"),
        (35, True, False, "dead"),  # killed while it was stopping
        (35, True, True, "stopped"),
    ],
)
def test_the_state_follows_from_the_last_report(
    engine: Engine, worker_id: UUID, silent: int, stopping: bool, stopped: bool, state: str
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Worker)
            .where(Worker.id == worker_id)
            .values(
                last_seen_at=func.now() - timedelta(seconds=silent),
                stopping_at=func.now() if stopping else None,
                stopped_at=func.now() if stopped else None,
            )
        )
    assert summary(engine) == [(state, 0, 1)]


@pytest.mark.parametrize(
    "lost",
    [
        {"attempt": 2},
        {"status": "retrying", "lease_expires_at": None},
        {"lease_expires_at": func.now() - timedelta(seconds=1)},
    ],
    ids=["taken over", "reaped", "lease expired"],
)
def test_a_lost_job_is_not_counted(
    engine: Engine, worker_id: UUID, queue_id: UUID, add_jobs: AddJobs, lost: dict[str, Any]
) -> None:
    first, second = (UUID(job_id) for job_id in add_jobs(engine, queue_id, 2))
    for job_id in (first, second):
        assert claim(engine, worker_id, job_id) is not None
    assert workers(engine)[0].busy == 2
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == first).values(**lost))
    worker = workers(engine)[0]
    assert worker.busy == 1
    with engine.connect() as connection:
        application_id = connection.scalar(select(Job.application_id).where(Job.id == second))
    assert worker.jobs == [{"id": str(second), "application_id": str(application_id), "task": "t"}]


@pytest.mark.parametrize(("hours", "listed"), [(23, True), (25, False)])
def test_a_worker_is_listed_for_a_day(
    engine: Engine, worker_id: UUID, hours: int, listed: bool
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Worker).values(
                started_at=func.now() - timedelta(days=9),
                last_seen_at=func.now() - timedelta(hours=hours),
            )
        )
    assert summary(engine) == ([("dead", 0, 1)] if listed else [])


def test_an_idle_worker_keeps_reporting(
    engine: Engine, supervisor: tuple[Supervisor, Thread]
) -> None:
    eventually(lambda: summary(engine) == [("active", 0, 2)])
    first = workers(engine)[0].last_seen_at
    eventually(lambda: workers(engine)[0].last_seen_at > first)


def test_a_worker_that_was_silent_is_active_again(
    engine: Engine, supervisor: tuple[Supervisor, Thread]
) -> None:
    eventually(lambda: len(workers(engine)) == 1)
    with Session(engine) as session, session.begin():
        session.execute(update(Worker).values(last_seen_at=func.now() - timedelta(minutes=5)))
        assert [worker.state for worker in list_workers(session)] == ["dead"]
    eventually(lambda: summary(engine) == [("active", 0, 2)])


def test_a_worker_that_was_deleted_adds_itself_again_and_runs_jobs(
    engine: Engine,
    redis: Redis,
    supervisor: tuple[Supervisor, Thread],
    queue_id: UUID,
    add_jobs: AddJobs,
) -> None:
    eventually(lambda: len(workers(engine)) == 1)
    before = workers(engine)[0]
    with engine.begin() as connection:
        connection.execute(delete(Worker))
    add_jobs(engine, queue_id)
    with engine.begin() as connection:
        connection.execute(update(Job).values(task="echo"))
    dispatch_batch(engine, redis)

    def done() -> bool:
        with engine.connect() as connection:
            return connection.scalar(select(Job.status)) == "completed"

    eventually(done)
    [after] = workers(engine)
    assert (after.id, after.host, after.slots) == (before.id, before.host, before.slots)
    assert after.state == "active"


def test_a_worker_is_busy_then_draining_then_stopped(
    engine: Engine,
    redis: Redis,
    supervisor: tuple[Supervisor, Thread],
    queue_id: UUID,
    add_jobs: AddJobs,
) -> None:
    add_jobs(engine, queue_id)
    with engine.begin() as connection:
        connection.execute(update(Job).values(task="sleep", payload=5))
    dispatch_batch(engine, redis)
    eventually(lambda: summary(engine) == [("active", 1, 2)])
    supervisor[0].stop()
    eventually(lambda: summary(engine) == [("draining", 1, 2)], 3)
    with engine.connect() as connection:
        stopping_at = connection.scalar(select(Worker.stopping_at))
    supervisor[1].join(20)
    assert summary(engine) == [("stopped", 0, 2)]
    with engine.connect() as connection:
        assert connection.scalar(select(Worker.stopping_at)) == stopping_at  # the first time counts
        assert connection.scalar(select(Job.status)) == "completed"


def test_a_killed_worker_is_dead_within_about_30_seconds(engine: Engine) -> None:
    worker = subprocess.Popen(
        [sys.executable, "-m", "taskflow.worker"],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(HANDLERS), os.environ.get("PYTHONPATH", "")]),
            "TASKFLOW_TASK_MODULES": "sample_handlers",
        },
    )
    try:
        eventually(lambda: [state for state, *_ in summary(engine)] == ["active"], 40)
        started = workers(engine)[0].started_at
        # The real interval, with no job running.
        eventually(lambda: workers(engine)[0].last_seen_at > started)
    finally:
        worker.kill()
        worker.wait()
    killed = time.monotonic()
    assert workers(engine)[0].state == "active"  # nothing told Postgres yet
    eventually(lambda: workers(engine)[0].state == "dead", 32)
    assert time.monotonic() - killed > 15


def test_older_workers_are_dead_after_the_upgrade(engine: Engine, as_owner: None) -> None:
    config = Config(Path(__file__).parents[2] / "alembic.ini")
    command.downgrade(config, "0024")
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO workers (host, started_at) VALUES ('h', now() - interval '1 hour')")
        )
    command.upgrade(config, "head")
    assert summary(engine) == [("dead", 0, 0)]
