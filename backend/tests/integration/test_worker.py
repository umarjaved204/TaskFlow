import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session

from taskflow.broker import ready
from taskflow.db.models import Application, Job, JobAttempt, Queue, Worker
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.promote import promote_batch
from taskflow.engine.reap import reap_batch
from taskflow.services.applications import (
    create_application,
    disable_application,
    enable_application,
)

type AddJobs = Callable[..., set[str]]

HANDLERS = Path(__file__).parents[1] / "handlers"


@pytest.fixture
def worker(
    engine: Engine, redis: Redis, tmp_path: Path
) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    """A real worker process and its output. There are no queues or jobs when it starts."""
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))
    redis.flushdb()
    with running_worker(tmp_path / "worker.log") as worker:
        yield worker


@contextmanager
def running_worker(path: Path, **settings: str) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    with path.open("wb") as stream:
        worker = subprocess.Popen(
            [sys.executable, "-m", "taskflow.worker"],
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(HANDLERS), os.environ.get("PYTHONPATH", "")]),
                "TASKFLOW_DATABASE_URL": os.environ["WORKER_DATABASE_URL"],
                "TASKFLOW_TASK_MODULES": "sample_handlers",
                "TASKFLOW_WORKER_SLOTS": "2",
                **settings,
            },
            stdout=stream,
            stderr=stream,
        )
    try:
        eventually(lambda: "Worker started" in path.read_text(), path)
        assert worker.poll() is None
        yield worker, path
    finally:
        worker.kill()
        worker.wait()


@pytest.fixture
def log(worker: tuple[subprocess.Popen[bytes], Path]) -> Path:
    return worker[1]


def eventually(check: Callable[[], bool], log: Path) -> None:
    deadline = time.monotonic() + 40
    while not check():
        assert time.monotonic() < deadline, log.read_text()[-3000:]
        time.sleep(0.1)


def lines(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_a_worker_runs_jobs_from_a_queue_created_after_it_started(
    engine: Engine,
    redis: Redis,
    log: Path,
    new_queue: Callable[[], UUID],
    add_jobs: AddJobs,
) -> None:
    time.sleep(2.5)  # with no queues, long enough for several turns of each slot
    assert [line["message"] for line in lines(log)] == ["Worker started"]

    queue_id = new_queue()
    bad_results = {
        "return_a_set": "invalid_result",
        "return_nan": "invalid_result",
        "return_nul": "invalid_result",
        "return_too_much": "result_too_large",
    }
    tasks = ["echo", "log", "fail", "fail_oddly", "fail_hugely", "nope", "die", *bad_results]
    ids = {}
    for task in tasks:
        ids[task] = UUID(add_jobs(engine, queue_id).pop())
        with engine.begin() as connection:
            connection.execute(update(Job).where(Job.id == ids[task]).values(task=task))
    while dispatch_batch(engine, redis):
        pass

    def ended() -> bool:
        with engine.connect() as connection:
            statuses = connection.scalars(select(Job.status)).all()
        return {str(status) for status in statuses} <= {"completed", "failed"}

    eventually(ended, log)
    with engine.connect() as connection:
        found = connection.execute(
            select(
                Job.task,
                Job.status,
                Job.result,
                JobAttempt.error_type,
                JobAttempt.error_message,
                JobAttempt.worker_id,
            ).join(JobAttempt, JobAttempt.job_id == Job.id)
        ).all()
        [worker_id] = connection.scalars(select(Worker.id)).all()
    rows = {row.task: row for row in found}
    assert len(found) == len(tasks)
    assert {row.worker_id for row in found} == {worker_id}
    assert {task: (str(row.status), row.error_type) for task, row in rows.items()} == {
        "echo": ("completed", None),
        "log": ("completed", None),
        "fail": ("failed", "ValueError"),
        "fail_oddly": ("failed", "ValueError"),
        "fail_hugely": ("failed", "ValueError"),
        "nope": ("failed", "unknown_task"),
        "die": ("failed", "process_died"),
        **{task: ("failed", error_type) for task, error_type in bad_results.items()},
    }
    assert rows["echo"].result["job_id"] == str(ids["echo"])
    assert rows["fail_oddly"].error_message == "nul � and half a pair ?"
    assert rows["fail_hugely"].error_message == "x" * 1999 + "…"
    assert not any("Traceback" in (row.error_message or "") for row in found)

    finished = [line for line in lines(log) if line["message"] == "Job finished"]
    assert len(finished) == len(tasks)

    # Every line about a job, whoever logged it, names the job, the attempt and the worker.
    messages: dict[str, list[str]] = {task: [] for task in tasks}
    task_of = {str(job_id): task for task, job_id in ids.items()}
    for line in lines(log):
        assert line["worker_id"] == str(worker_id)
        if line["message"] == "Worker started":
            continue
        assert line["attempt"] == 1, line["message"]
        messages[task_of[line["job_id"]]].append(line["message"])
        if line["message"] == "The handler failed":
            assert "raise ValueError" in line["traceback"]
    plain, failed = ["Job started", "Job finished"], ["Job started", "The handler failed"]
    assert messages == {
        "echo": plain,
        "log": ["Job started", "from the handler", "from a thread", "Job finished"],
        "fail": [*failed, "Job finished"],
        "fail_oddly": [*failed, "Job finished"],
        "fail_hugely": [*failed, "Job finished"],
        "nope": plain,
        "die": plain,
        **dict.fromkeys(bad_results, plain),
    }


def test_a_traceback_is_logged_but_never_returned(
    log: Path, client: TestClient, new_app: Callable[[], dict[str, str]]
) -> None:
    app = new_app()
    client.post("/api/v1/queues", headers=app, json={"name": "q"})
    body = {"queue": "q", "task": "fail", "max_retries": 0}
    job = client.post("/api/v1/jobs", headers=app, json=body).json()
    url = f"/api/v1/jobs/{job['id']}"
    eventually(lambda: client.get(url, headers=app).json()["status"] == "failed", log)
    for response in (client.get(url, headers=app), client.get(f"{url}/attempts", headers=app)):
        assert "no such address" in response.text
        assert "Traceback" not in response.text
        assert "sample_handlers" not in response.text
    [failure] = [line for line in lines(log) if line["message"] == "The handler failed"]
    assert "sample_handlers" in failure["traceback"]


def test_a_worker_leaves_a_paused_queue_alone_until_it_is_resumed(
    log: Path, client: TestClient, new_app: Callable[[], dict[str, str]]
) -> None:
    app = new_app()
    client.post("/api/v1/queues", headers=app, json={"name": "q"})

    def submit() -> str:
        body = {"queue": "q", "task": "echo"}
        created = client.post("/api/v1/jobs", headers=app, json=body)
        assert created.status_code == 201  # also while the queue is paused
        return f"/api/v1/jobs/{created.json()['id']}"

    def statuses(urls: list[str]) -> set[str]:
        return {client.get(url, headers=app).json()["status"] for url in urls}

    first = submit()
    eventually(lambda: statuses([first]) == {"completed"}, log)
    client.post("/api/v1/queues/q/pause", headers=app)
    waiting = [submit() for _ in range(5)]
    time.sleep(6)  # long enough for the worker to read the queues again
    assert statuses(waiting) == {"pending"}
    client.post("/api/v1/queues/q/resume", headers=app)
    eventually(lambda: statuses(waiting) == {"completed"}, log)
    assert {line["level"] for line in lines(log)} == {"info"}


def test_a_worker_drops_the_queues_of_a_disabled_application(
    engine: Engine, redis: Redis, log: Path, client: TestClient, new_app: Callable[[], Any]
) -> None:
    app = new_app()
    client.post("/api/v1/queues", headers=app, json={"name": "q"})
    with engine.connect() as connection:
        queue = connection.execute(select(Queue.id, Queue.application_id)).one()

    def submit() -> UUID:
        body = {"queue": "q", "task": "echo"}
        return UUID(client.post("/api/v1/jobs", headers=app, json=body).json()["id"])

    def status(job_id: UUID) -> str:
        with engine.connect() as connection:
            return connection.execute(select(Job.status).where(Job.id == job_id)).scalar_one()

    first = submit()
    eventually(lambda: status(first) == "completed", log)
    with Session(engine) as session, session.begin():
        disable_application(session, queue.application_id, actor="test")
    time.sleep(8)  # long enough to read the queues again and to end a pop that had begun
    ready.push(redis, [(first, queue.id, 0.0)])
    time.sleep(3)
    assert redis.zcard(ready.key(queue.id)) == 1  # nobody pops from it any more
    with Session(engine) as session, session.begin():
        enable_application(session, queue.application_id, actor="test")
    second = submit()
    eventually(lambda: status(second) == "completed", log)
    assert {line["level"] for line in lines(log)} == {"info"}


@pytest.fixture
def shop(engine: Engine, redis: Redis) -> Callable[..., UUID]:
    """A function that adds a queue to an application, and the application if it is new."""
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))
    redis.flushdb()

    def add_queue(name: str, application: str = "shop") -> UUID:
        with Session(engine) as session, session.begin():
            owner = session.scalar(select(Application).where(Application.name == application))
            owner = owner or create_application(session, application, actor="test")
            queue = Queue(
                application_id=owner.id,
                name=name,
                default_timeout_seconds=60,
                max_retries=0,
                retry_initial_delay_seconds=1,
                retry_multiplier=1,
                retry_max_delay_seconds=1,
            )
            session.add(queue)
            session.flush()
            return queue.id

    return add_queue


def test_a_limited_worker_runs_only_the_jobs_of_its_queues(
    engine: Engine, redis: Redis, tmp_path: Path, shop: Callable[..., UUID], add_jobs: AddJobs
) -> None:
    emails, bulk, namesake = shop("emails"), shop("bulk"), shop("emails", "other")

    def add(queue_id: UUID, count: int = 1) -> None:
        add_jobs(engine, queue_id, count)
        with engine.begin() as connection:
            connection.execute(update(Job).where(Job.status == "pending").values(task="echo"))
        while dispatch_batch(engine, redis):
            pass

    def jobs(queue_id: UUID) -> dict[str, int]:
        with engine.connect() as connection:
            query = select(Job.status, func.count()).where(Job.queue_id == queue_id)
            return {str(status): n for status, n in connection.execute(query.group_by(Job.status))}

    add(bulk, 50)
    add(namesake, 50)
    queues = {"TASKFLOW_WORKER_QUEUES": "shop/emails, shop/later"}
    with running_worker(tmp_path / "limited.log", **queues) as (_, log):
        add(emails, 3)
        eventually(lambda: jobs(emails) == {"completed": 3}, log)

        with engine.begin() as connection:
            paused = update(Queue).where(Queue.id == emails).values(paused_at=func.now())
            connection.execute(paused)
        time.sleep(6)  # long enough to read the queues again
        later = shop("later")
        created = time.monotonic()
        add(later)
        eventually(lambda: jobs(later) == {"completed": 1}, log)
        assert time.monotonic() - created < 10  # 5 s to notice it, and time to run the job
        with engine.begin() as connection:
            connection.execute(paused.values(paused_at=None))
            connection.execute(
                update(Application).values(disabled_at=func.now())  # of both applications
            )
        time.sleep(8)  # and to end a pop that had begun
        with engine.begin() as connection:
            job_id = connection.scalar(select(Job.id).where(Job.queue_id == emails).limit(1))
        assert job_id is not None
        ready.push(redis, [(job_id, emails, 0.0)])
        time.sleep(3)
        assert redis.zcard(ready.key(emails)) == 1  # nobody pops from it

        warnings = [line for line in lines(log) if line["level"] != "info"]
        assert [line["queue"] for line in warnings] == ["shop/later"]  # once, not every 5 s
    assert (jobs(bulk), jobs(namesake)) == ({"queued": 50}, {"queued": 50})
    with engine.connect() as connection:
        assert connection.scalar(select(Worker.queues)) == ["shop/emails", "shop/later"]


def test_a_failing_job_is_retried_by_real_processes(
    engine: Engine, log: Path, client: TestClient, new_app: Callable[[], dict[str, str]]
) -> None:
    app = new_app()
    queue = {"name": "q", "max_retries": 2, "retry_initial_delay_seconds": 1}
    client.post("/api/v1/queues", headers=app, json=queue)
    scheduler = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"])
    try:
        body = {"queue": "q", "task": "fail"}
        job = client.post("/api/v1/jobs", headers=app, json=body).json()
        url = f"/api/v1/jobs/{job['id']}"
        eventually(lambda: client.get(url, headers=app).json()["status"] == "failed", log)
    finally:
        scheduler.terminate()
        scheduler.wait(10)
    with engine.connect() as connection:
        query = select(JobAttempt.__table__).order_by(JobAttempt.attempt)
        history = connection.execute(query).all()
    assert [row.attempt for row in history] == [1, 2, 3]
    for previous, retry in pairwise(history):  # all times are from the database clock
        waited = (retry.started_at - previous.finished_at).total_seconds()
        assert waited >= previous.retry_delay_seconds
    ends = [line["status"] for line in lines(log) if line["message"] == "Job finished"]
    assert ends == ["retrying", "retrying", "failed"]


def expire_leases(engine: Engine) -> None:
    """Instead of waiting 30 s. A worker that was still alive would renew them again."""
    with engine.begin() as connection:
        connection.execute(update(Job).values(lease_expires_at=func.now() - timedelta(seconds=1)))


def test_a_handler_stuck_in_a_loop_is_stopped_soon_after_a_cancel(
    log: Path, client: TestClient, new_app: Callable[[], dict[str, str]]
) -> None:
    app = new_app()
    client.post("/api/v1/queues", headers=app, json={"name": "q"})
    job = client.post("/api/v1/jobs", headers=app, json={"queue": "q", "task": "busy"}).json()
    url = f"/api/v1/jobs/{job['id']}"
    eventually(lambda: client.get(url, headers=app).json()["status"] == "running", log)
    started = time.monotonic()
    assert client.post(f"{url}/cancel", headers=app).status_code == 202
    eventually(lambda: client.get(url, headers=app).json()["status"] == "cancelled", log)
    assert time.monotonic() - started < 12  # leases are renewed every 10 s
    assert lines(log)[-1]["message"] == "Job cancelled"


def test_another_worker_completes_the_job_of_one_that_was_killed(
    engine: Engine,
    worker: tuple[subprocess.Popen[bytes], Path],
    tmp_path: Path,
    queue_id: UUID,
    add_jobs: AddJobs,
) -> None:
    process, log = worker
    add_jobs(engine, queue_id)
    with engine.begin() as connection:
        connection.execute(update(Queue).values(retry_initial_delay_seconds=1))
        connection.execute(update(Job).values(task="hang_once", max_retries=1))
    scheduler = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"])
    try:
        eventually(lambda: "Job started" in log.read_text(), log)
        process.kill()
        process.wait(10)
        with running_worker(tmp_path / "second.log") as (_, second_log):
            expire_leases(engine)

            def completed() -> bool:
                with engine.connect() as connection:
                    return connection.scalar(select(Job.status)) == "completed"

            eventually(completed, second_log)
    finally:
        scheduler.terminate()
        scheduler.wait(10)
    with engine.connect() as connection:
        assert connection.execute(select(Job.result, Job.failure_count)).one() == (2, 1)
        query = select(JobAttempt.__table__).order_by(JobAttempt.attempt)
        first, second = connection.execute(query).all()
    assert (first.outcome, first.error_type) == ("failed", "lease_expired")
    assert second.outcome == "completed"
    assert first.worker_id != second.worker_id


def test_a_job_that_always_kills_its_worker_ends_up_failed(
    engine: Engine,
    redis: Redis,
    worker: tuple[subprocess.Popen[bytes], Path],
    tmp_path: Path,
    queue_id: UUID,
    add_jobs: AddJobs,
) -> None:
    add_jobs(engine, queue_id)
    with engine.begin() as connection:
        connection.execute(update(Job).values(task="kill_worker", max_retries=1))

    def run_and_die(process: subprocess.Popen[bytes], log: Path) -> None:
        dispatch_batch(engine, redis)
        eventually(lambda: process.poll() is not None, log)
        expire_leases(engine)
        assert reap_batch(engine) == 1

    run_and_die(*worker)
    with engine.begin() as connection:
        assert connection.scalar(select(Job.status)) == "retrying"
        connection.execute(update(Job).values(ready_at=func.now()))  # skip the backoff
    assert promote_batch(engine) == 1
    with running_worker(tmp_path / "second.log") as second:
        run_and_die(*second)
    with engine.connect() as connection:
        job = connection.execute(select(Job.status, Job.failure_count, Job.failure_reason)).one()
        errors = connection.scalars(select(JobAttempt.error_type)).all()
    assert job == ("failed", 2, "retries_exhausted")
    assert errors == ["lease_expired", "lease_expired"]


@pytest.mark.parametrize(
    ("setting", "value"),
    [("TASKFLOW_TASK_MODULES", " , "), ("TASKFLOW_WORKER_QUEUES", "shop/emails,reports")],
)
def test_a_worker_with_a_bad_setting_refuses_to_start(setting: str, value: str) -> None:
    worker = subprocess.run(
        [sys.executable, "-m", "taskflow.worker"],
        env={**os.environ, "TASKFLOW_TASK_MODULES": "sample_handlers", setting: value},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert worker.returncode == 1
    assert setting in worker.stderr
    assert len(worker.stderr.splitlines()) == 1


if sys.platform != "win32":  # where a process cannot be sent SIGTERM

    def test_sigterm_lets_a_job_longer_than_the_real_lease_finish(
        engine: Engine,
        redis: Redis,
        worker: tuple[subprocess.Popen[bytes], Path],
        queue_id: UUID,
        add_jobs: AddJobs,
    ) -> None:
        process, log = worker
        [job_id] = add_jobs(engine, queue_id)
        with engine.begin() as connection:
            connection.execute(update(Job).values(task="sleep", payload=33))
        dispatch_batch(engine, redis)
        eventually(lambda: "Job started" in log.read_text(), log)
        process.send_signal(signal.SIGTERM)
        assert process.wait(50) == 0, log.read_text()
        with engine.connect() as connection:
            job = connection.execute(select(Job.status, Job.result).where(Job.id == UUID(job_id)))
            assert job.one() == ("completed", "slept")
        assert [line["message"] for line in lines(log)][-3:] == [
            "Worker stopping; running jobs may finish",
            "Job finished",
            "Worker stopped",
        ]

    def test_sigterm_releases_a_job_that_passes_the_deadline(
        engine: Engine, redis: Redis, tmp_path: Path, queue_id: UUID, add_jobs: AddJobs
    ) -> None:
        [job_id] = add_jobs(engine, queue_id)
        with engine.begin() as connection:
            connection.execute(
                update(Job).where(Job.id == UUID(job_id)).values(task="sleep", payload=60)
            )
        dispatch_batch(engine, redis)
        with running_worker(tmp_path / "w.log", TASKFLOW_SHUTDOWN_SECONDS="2") as (process, log):
            eventually(lambda: "Job started" in log.read_text(), log)
            process.send_signal(signal.SIGTERM)
            assert process.wait(10) == 0, log.read_text()
            assert [line["message"] for line in lines(log)][-3:] == [
                "Worker stopping; running jobs may finish",
                "Job released",
                "Worker stopped",
            ]
        with engine.connect() as connection:
            query = select(Job.status, Job.failure_count).where(Job.id == UUID(job_id))
            assert connection.execute(query).one() == ("pending", 0)
