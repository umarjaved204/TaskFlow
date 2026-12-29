import io
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select, update

from taskflow.db.models import Job
from taskflow.domain.states import JobStatus
from taskflow.engine.loop import Loop
from taskflow.engine.promote import promote_batch

type AddJobs = Callable[..., set[str]]


def add_waiting(
    engine: Engine,
    queue_id: UUID,
    add_jobs: AddJobs,
    due_in: float,
    status: JobStatus = JobStatus.RETRYING,
) -> UUID:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(status=status, ready_at=func.now() + timedelta(seconds=due_in))
        )
    return job_id


def status(engine: Engine, job_id: UUID) -> JobStatus | None:
    with engine.connect() as connection:
        return connection.scalar(select(Job.status).where(Job.id == job_id))


@pytest.mark.parametrize("waiting", [JobStatus.SCHEDULED, JobStatus.RETRYING])
def test_only_due_jobs_become_pending(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, waiting: JobStatus
) -> None:
    due = add_waiting(engine, queue_id, add_jobs, -1, waiting)
    early = add_waiting(engine, queue_id, add_jobs, 60, waiting)
    while promote_batch(engine):
        pass
    assert status(engine, due) == "pending"
    assert status(engine, early) == waiting


def test_a_retry_that_another_scheduler_has_locked_is_skipped(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs
) -> None:
    locked = add_waiting(engine, queue_id, add_jobs, -1)
    free = add_waiting(engine, queue_id, add_jobs, -1)
    with engine.begin() as other:
        other.execute(select(Job.id).where(Job.id == locked).with_for_update())
        while promote_batch(engine):  # would hang here if it waited
            pass
        assert status(engine, free) == "pending"
        assert status(engine, locked) == "retrying"
    promote_batch(engine)
    assert status(engine, locked) == "pending"


def test_the_scheduler_process_promotes_due_jobs_while_redis_is_down(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, tmp_path: Path
) -> None:
    path = tmp_path / "scheduler.log"  # not a pipe: a full one would block the scheduler
    with path.open("wb") as stream:
        process = subprocess.Popen(
            [sys.executable, "-m", "taskflow.scheduler"],
            env={**os.environ, "TASKFLOW_REDIS_URL": "redis://127.0.0.1:1/0"},
            stderr=stream,
        )
    try:
        # The second one comes after a sweep in which dispatch failed.
        for waiting in (JobStatus.RETRYING, JobStatus.SCHEDULED):
            job_id = add_waiting(engine, queue_id, add_jobs, -1, waiting)
            deadline = time.monotonic() + 15
            while status(engine, job_id) != "pending":
                assert time.monotonic() < deadline
                time.sleep(0.05)
        time.sleep(1.5)
        assert status(engine, job_id) == "pending"  # not queued: Redis never got it
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(10)
    assert path.read_text().count("Dispatch failed") == 1


def test_due_retries_do_not_wait_until_all_lost_jobs_are_taken_back(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, tmp_path: Path
) -> None:
    lost = add_jobs(engine, queue_id, 1500)
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.queue_id == queue_id)
            .values(status=JobStatus.RUNNING, lease_expires_at=func.now() - timedelta(seconds=1))
        )
    still_running = select(func.count()).where(
        Job.queue_id == queue_id, Job.status == JobStatus.RUNNING
    )

    def running() -> int:
        with engine.connect() as connection:
            return connection.scalar(still_running) or 0

    with (tmp_path / "scheduler.log").open("wb") as stream:
        process = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"], stderr=stream)
    try:
        deadline = time.monotonic() + 20
        while running() == len(lost):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        job_id = add_waiting(engine, queue_id, add_jobs, -1)  # reaping has started
        while status(engine, job_id) == "retrying":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert running() > 0
    finally:
        process.terminate()
        process.wait(10)
    with engine.begin() as connection:  # leave no lost jobs to the other tests
        connection.execute(
            update(Job)
            .where(Job.queue_id == queue_id)
            .values(status=JobStatus.COMPLETED, finished_at=func.now())
        )


def test_a_failing_task_does_not_stop_the_others(output: io.StringIO) -> None:
    three_turns, turns = Event(), []

    def fail() -> int:
        raise ValueError

    def count() -> int:
        turns.append(1)
        if len(turns) == 3:
            three_turns.set()
        return 0

    loop = Loop({"Failing": fail, "Counting": count}, interval=0.01)
    thread = Thread(target=loop.run, daemon=True)
    thread.start()
    assert three_turns.wait(10)
    loop.stop()
    thread.join(10)
    assert not thread.is_alive()
    assert output.getvalue().count("Failing failed") == 1  # once, not on every turn
    assert "Counting failed" not in output.getvalue()
