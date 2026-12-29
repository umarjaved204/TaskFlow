"""Creating jobs from schedules that are due."""

import io
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from threading import Barrier, Thread
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, insert, select, update
from sqlalchemy.orm import Session

from taskflow.db.models import Job, Queue, Schedule
from taskflow.domain.cron import InvalidCronError
from taskflow.domain.states import FINISHED, UNFINISHED, JobStatus
from taskflow.engine.claim import claim
from taskflow.engine.fire import fire_batch
from taskflow.services.applications import disable_application, enable_application

type AddSchedule = Callable[..., UUID]


def fire_all(engine: Engine) -> None:
    while fire_batch(engine):
        pass


def database_time(engine: Engine) -> datetime:
    with engine.connect() as connection:
        return connection.execute(select(func.now())).scalar_one()


@pytest.fixture
def add_schedule(engine: Engine, queue_id: UUID) -> AddSchedule:
    """A function that adds a schedule, due a minute ago unless told otherwise."""
    # Those left by other tests. Firing them is not enough: they could come due again meanwhile.
    with engine.begin() as connection:
        connection.execute(delete(Schedule))

    def add(due: timedelta = timedelta(minutes=-1), **fields: Any) -> UUID:
        with engine.begin() as connection:
            application_id = connection.scalar(
                select(Queue.application_id).where(Queue.id == queue_id)
            )
            values = {
                "application_id": application_id,
                "queue_id": queue_id,
                "name": f"s-{uuid4()}",
                "cron": "0 0 1 1 *",
                "timezone": "UTC",
                "task": "t",
                "payload": {"a": 1},
                "priority": 0,
                "overlap": "skip",
                "next_run_at": func.now() + due,
                **fields,
            }
            return connection.scalars(insert(Schedule).values(values).returning(Schedule.id)).one()

    return add


def jobs_of(engine: Engine, schedule_id: UUID) -> Sequence[Any]:
    with engine.connect() as connection:
        query = select(Job.__table__).where(Job.schedule_id == schedule_id)
        return connection.execute(query.order_by(Job.id)).all()


def next_run_at(engine: Engine, schedule_id: UUID) -> datetime | None:
    with engine.connect() as connection:
        return connection.scalar(select(Schedule.next_run_at).where(Schedule.id == schedule_id))


def test_two_schedulers_released_together_create_one_job_per_run(
    engine: Engine, add_schedule: AddSchedule
) -> None:
    for _ in range(5):
        ids = [add_schedule() for _ in range(20)]
        due = {schedule_id: next_run_at(engine, schedule_id) for schedule_id in ids}
        together = Barrier(2)
        fired: list[int] = []

        def run(together: Barrier = together, fired: list[int] = fired) -> None:
            together.wait(10)
            fired.append(fire_batch(engine))

        threads = [Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert len(fired) == 2
        assert sum(fired) == 20  # none was handled twice
        for schedule_id in ids:
            [job] = jobs_of(engine, schedule_id)
            assert job.scheduled_for == due[schedule_id]


def test_a_late_run_happens_once_and_does_not_jump_the_queue(
    engine: Engine, add_schedule: AddSchedule
) -> None:
    schedule_id = add_schedule(timedelta(hours=-1), cron="* * * * *")
    due = next_run_at(engine, schedule_id)
    fire_all(engine)
    [job] = jobs_of(engine, schedule_id)  # one, not sixty
    assert job.scheduled_for == due
    assert (job.status, job.ready_at) == ("pending", job.created_at)
    now, following = database_time(engine), next_run_at(engine, schedule_id)
    assert following is not None
    assert timedelta(minutes=-1) < following - now <= timedelta(minutes=1)
    assert following > job.created_at


def test_a_run_uses_the_schedules_settings_or_else_the_queues(
    engine: Engine, queue_id: UUID, add_schedule: AddSchedule
) -> None:
    plain = add_schedule()
    own = add_schedule(timeout_seconds=7, max_retries=0, priority=9, payload=None)
    with engine.begin() as connection:  # after the schedules were made
        connection.execute(
            update(Queue)
            .where(Queue.id == queue_id)
            .values(default_timeout_seconds=33, max_retries=2)
        )
    fire_all(engine)
    found = [
        (job.queue_id, job.task, job.payload, job.timeout_seconds, job.max_retries, job.priority)
        for schedule_id in (plain, own)
        for job in jobs_of(engine, schedule_id)
    ]
    assert found == [(queue_id, "t", {"a": 1}, 33, 2, 0), (queue_id, "t", None, 7, 0, 9)]


def test_only_due_schedules_fire(engine: Engine, add_schedule: AddSchedule) -> None:
    early = add_schedule(timedelta(minutes=1))
    paused = add_schedule(next_run_at=None, paused_at=func.now())
    assert fire_batch(engine) == 0
    assert jobs_of(engine, early) == jobs_of(engine, paused) == []


def test_dying_between_the_job_and_the_next_time_keeps_neither(
    engine: Engine, add_schedule: AddSchedule
) -> None:
    schedule_id = add_schedule()
    due = next_run_at(engine, schedule_id)
    script = """
import os
from taskflow.config import Settings
from taskflow.connections import connect_postgres
from taskflow.engine import fire

insert_job = fire.insert_job
def insert_then_die(*args, **kwargs):
    assert insert_job(*args, **kwargs) is not None
    os._exit(9)

fire.insert_job = insert_then_die
fire.fire_batch(connect_postgres(Settings(), pool_size=1))
"""
    died = subprocess.run([sys.executable, "-c", script], timeout=30, check=False)  # noqa: S603
    assert died.returncode == 9
    assert jobs_of(engine, schedule_id) == []
    assert next_run_at(engine, schedule_id) == due

    deadline = time.monotonic() + 15
    while not jobs_of(engine, schedule_id):  # Postgres may need a moment to drop the dead lock
        assert time.monotonic() < deadline
        fire_batch(engine)
    fire_all(engine)
    [job] = jobs_of(engine, schedule_id)
    assert job.scheduled_for == due


def test_a_run_time_that_already_has_a_job_gets_no_second_one(
    engine: Engine, add_schedule: AddSchedule
) -> None:
    """The database clock can be set back. The schedule must then carry on, not get stuck."""
    schedule_id = add_schedule()
    due = next_run_at(engine, schedule_id)
    fire_all(engine)
    with engine.begin() as connection:
        connection.execute(
            update(Schedule).where(Schedule.id == schedule_id).values(next_run_at=due)
        )
    fire_all(engine)
    assert len(jobs_of(engine, schedule_id)) == 1
    following = next_run_at(engine, schedule_id)
    assert following is not None
    assert following > datetime.now(UTC)


def test_a_schedule_that_cannot_fire_does_not_hold_up_the_others(
    engine: Engine, add_schedule: AddSchedule
) -> None:
    broken = add_schedule(timedelta(minutes=-2), cron="0 0 30 2 *")  # so it comes first
    fine = add_schedule()
    try:
        with pytest.raises(InvalidCronError) as raised:
            fire_batch(engine)
        assert raised.value.__notes__ == [f"Schedule {broken}"]
        assert len(jobs_of(engine, fine)) == 1
        assert jobs_of(engine, broken) == []
    finally:
        with engine.begin() as connection:
            connection.execute(delete(Schedule).where(Schedule.id == broken))


@pytest.mark.parametrize("overlap", ["skip", "allow"])
@pytest.mark.parametrize("status", JobStatus)
def test_whether_an_earlier_job_prevents_a_run(
    engine: Engine,
    add_schedule: AddSchedule,
    output: io.StringIO,
    status: JobStatus,
    overlap: str,
) -> None:
    schedule_id = add_schedule(overlap=overlap)
    fire_all(engine)
    [first] = jobs_of(engine, schedule_id)
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == first.id)
            .values(status=status, finished_at=func.now() if status in FINISHED else None)
        )
        connection.execute(
            update(Schedule).where(Schedule.id == schedule_id).values(next_run_at=func.now())
        )
    fire_all(engine)
    skipped = overlap == "skip" and status in UNFINISHED
    assert len(jobs_of(engine, schedule_id)) == (1 if skipped else 2)
    assert ("Skipped a run" in output.getvalue()) == skipped
    following = next_run_at(engine, schedule_id)  # either way, it goes on to the next time
    assert following is not None
    assert following > database_time(engine)


def test_the_scheduler_process_fires_and_dispatches(
    engine: Engine, add_schedule: AddSchedule
) -> None:
    process = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"])
    try:
        schedule_id = add_schedule()
        deadline = time.monotonic() + 15
        while [job.status for job in jobs_of(engine, schedule_id)] != ["queued"]:
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        process.terminate()
        process.wait(10)


def test_a_job_names_its_schedule_and_outlives_it(
    engine: Engine, client: TestClient, new_app: Callable[[], dict[str, str]], worker_id: UUID
) -> None:
    app = new_app()
    client.post("/api/v1/queues", headers=app, json={"name": "q"})
    body = {"name": "s", "queue": "q", "task": "t", "cron": "0 0 1 1 *"}
    client.post("/api/v1/schedules", headers=app, json=body)
    by_hand = client.post("/api/v1/jobs", headers=app, json={"queue": "q", "task": "t"}).json()
    assert (by_hand["schedule"], by_hand["scheduled_for"]) == (None, None)
    newest = select(Schedule.id).order_by(Schedule.id.desc()).limit(1).scalar_subquery()
    with engine.begin() as connection:
        due = connection.scalar(
            update(Schedule)
            .where(Schedule.id == newest)
            .values(next_run_at=func.now() - timedelta(minutes=1))
            .returning(Schedule.next_run_at)
        )
    fire_all(engine)
    job = client.get("/api/v1/jobs", headers=app).json()["items"][0]
    assert job["schedule"] == "s"
    assert datetime.fromisoformat(job["scheduled_for"]) == due

    assert client.delete("/api/v1/schedules/s", headers=app).status_code == 204
    after = client.get(f"/api/v1/jobs/{job['id']}", headers=app).json()
    assert (after["schedule"], after["scheduled_for"]) == (None, job["scheduled_for"])
    assert claim(engine, worker_id, UUID(job["id"])) is not None  # it was waiting, and still runs


def test_schedules_of_a_disabled_application_wait_and_then_fire_once(
    engine: Engine, queue_id: UUID, add_schedule: AddSchedule
) -> None:
    schedule_id = add_schedule(timedelta(hours=-1), cron="* * * * *")
    due = next_run_at(engine, schedule_id)
    with engine.connect() as connection:
        application_id = connection.execute(
            select(Queue.application_id).where(Queue.id == queue_id)
        ).scalar_one()
    with Session(engine) as session, session.begin():
        disable_application(session, application_id, actor="test")
    fire_all(engine)
    assert jobs_of(engine, schedule_id) == []
    assert next_run_at(engine, schedule_id) == due

    with Session(engine) as session, session.begin():
        enable_application(session, application_id, actor="test")
    fire_all(engine)
    [job] = jobs_of(engine, schedule_id)
    assert job.scheduled_for == due
    following = next_run_at(engine, schedule_id)
    assert following is not None
    assert following > job.ready_at


def test_a_disabled_application_does_not_hold_up_the_schedules_of_others(
    engine: Engine, new_queue: Callable[[], UUID], add_schedule: AddSchedule
) -> None:
    waiting = add_schedule(timedelta(hours=-1))
    with engine.connect() as connection:
        ours, other = (
            connection.execute(query).one()
            for query in (
                select(Schedule.application_id).where(Schedule.id == waiting),
                select(Queue.id, Queue.application_id).where(Queue.id == new_queue()),
            )
        )
    with Session(engine) as session, session.begin():
        disable_application(session, ours.application_id, actor="test")
    firing = add_schedule(queue_id=other.id, application_id=other.application_id)
    fire_all(engine)
    assert len(jobs_of(engine, firing)) == 1
    assert jobs_of(engine, waiting) == []
