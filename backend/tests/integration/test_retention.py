"""What is deleted once it is old, and that nothing else is."""

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, create_engine, delete, event, func, insert, select, text, update

from taskflow.db.models import AdminSession, AuditRecord, Job, JobAttempt, LoginThrottle, Worker
from taskflow.domain.states import FINISHED, JobStatus
from taskflow.services import jobs, retention
from taskflow.services.retention import (
    delete_audit_records,
    delete_jobs,
    delete_sessions,
    delete_sign_in_counters,
    delete_workers,
)

type AddJobs = Callable[..., set[str]]
type AddJob = Callable[..., UUID]
type Headers = dict[str, str]

URL = "/api/v1/jobs"
KEEP = timedelta(days=30)
BLOCKED = text(
    "SELECT count(*) FROM pg_stat_activity"
    " WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
)


@pytest.fixture(autouse=True)
def empty(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE applications, workers, audit_log, admin_sessions, login_throttle CASCADE"
            )
        )


@pytest.fixture
def add_job(engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs) -> AddJob:
    """A function that adds a job in this state with one attempt, all of it this many days old."""

    def add(days: float, status: JobStatus = JobStatus.COMPLETED) -> UUID:
        job_id = UUID(add_jobs(engine, queue_id).pop())
        then = func.now() - timedelta(days=days)
        with engine.begin() as connection:
            connection.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(
                    status=status,
                    created_at=then,
                    ready_at=then,
                    attempt=1,
                    finished_at=then if status in FINISHED else None,
                )
            )
            connection.execute(
                insert(JobAttempt).values(
                    job_id=job_id,
                    attempt=1,
                    worker_id=worker_id,
                    ready_at=then,
                    started_at=then,
                    finished_at=then,
                )
            )
        return job_id

    return add


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    headers = new_app()
    client.post("/api/v1/queues", headers=headers, json={"name": "q"})
    return headers


def submit(client: TestClient, app: Headers, payload: int = 1) -> Response:
    body = {"queue": "q", "task": "t", "payload": payload}
    return client.post(URL, headers={**app, "Idempotency-Key": "k"}, json=body)


def finish_long_ago(engine: Engine, job_id: str, status: JobStatus = JobStatus.COMPLETED) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == UUID(job_id))
            .values(status=status, finished_at=func.now() - timedelta(days=31))
        )


def left(engine: Engine) -> set[UUID]:
    """The jobs that are left. Each must still have its attempt, and no other may have one."""
    # Both from one moment, or a deletion could come in between.
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        found = set(connection.scalars(select(Job.id)))
        assert set(connection.scalars(select(JobAttempt.job_id))) == found
    return found


def wait_until(check: Callable[[], Any], what: str, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


def wait_until_blocked(engine: Engine) -> None:
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher:
        wait_until(lambda: watcher.scalar(BLOCKED), "nothing waited for a lock", 10)


@contextmanager
def scheduler(log: Path, **env: str) -> Iterator[None]:
    with log.open("wb") as stream:
        process = subprocess.Popen(
            [sys.executable, "-m", "taskflow.scheduler"], env={**os.environ, **env}, stderr=stream
        )
    try:
        yield
        assert process.poll() is None, log.read_text()
    finally:
        process.terminate()
        process.wait(10)


def test_only_jobs_that_finished_long_ago_are_deleted(engine: Engine, add_job: AddJob) -> None:
    recent = {add_job(29.9, status) for status in JobStatus}
    unfinished = {add_job(400, status) for status in JobStatus if status not in FINISHED}
    for status in FINISHED:
        add_job(30.1, status)
    assert delete_jobs(engine, KEEP) == 3
    assert left(engine) == recent | unfinished
    assert delete_jobs(engine, KEEP) == 0


def test_the_age_counts_from_the_end_and_not_from_the_submission(
    engine: Engine, add_job: AddJob
) -> None:
    job_id = add_job(400)
    with engine.begin() as connection:
        connection.execute(update(Job).values(finished_at=func.now() - timedelta(days=1)))
    assert delete_jobs(engine, KEEP) == 0
    assert left(engine) == {job_id}


def test_the_oldest_go_first_one_batch_at_a_time(
    engine: Engine, add_job: AddJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "BATCH_SIZE", 2)
    a, b, c, _, _ = (add_job(days) for days in (31, 33, 32, 35, 34))
    assert delete_jobs(engine, KEEP) == 2
    assert left(engine) == {a, b, c}
    assert [delete_jobs(engine, KEEP) for _ in range(3)] == [2, 1, 0]


def test_two_schedulers_do_not_wait_for_each_other(engine: Engine, add_job: AddJob) -> None:
    locked, _ = add_job(32), add_job(31)
    with engine.begin() as other:
        other.execute(select(Job.id).where(Job.id == locked).with_for_update())
        assert delete_jobs(engine, KEEP) == 1  # would hang here if it waited
        assert left(engine) == {locked}
    assert delete_jobs(engine, KEEP) == 1


def test_a_retry_that_comes_first_keeps_the_job(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    job_id = submit(client, app).json()["id"]
    finish_long_ago(engine, job_id, JobStatus.FAILED)
    with engine.begin() as retrying:
        retrying.execute(select(Job.id).where(Job.id == UUID(job_id)).with_for_update())
        assert delete_jobs(engine, KEEP) == 0
    assert client.post(f"{URL}/{job_id}/retry", headers=app).status_code == 200
    assert delete_jobs(engine, KEEP) == 0
    assert client.get(f"{URL}/{job_id}", headers=app).json()["status"] in ("pending", "queued")


def test_a_retry_that_comes_second_finds_no_job(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    job_id = submit(client, app).json()["id"]
    finish_long_ago(engine, job_id, JobStatus.FAILED)
    with ThreadPoolExecutor(1) as pool:
        with engine.begin() as deleting:
            deleting.execute(delete(Job).where(Job.id == UUID(job_id)))
            retry = pool.submit(client.post, f"{URL}/{job_id}/retry", headers=app)
            wait_until_blocked(engine)
        assert retry.result(10).status_code == 404


def test_a_retry_and_a_deletion_at_once(engine: Engine, client: TestClient, app: Headers) -> None:
    for _ in range(30):
        job_id = submit(client, app).json()["id"]
        finish_long_ago(engine, job_id, JobStatus.FAILED)
        together = Barrier(2)

        def retry() -> int:
            together.wait(10)  # noqa: B023
            return client.post(f"{URL}/{job_id}/retry", headers=app).status_code  # noqa: B023

        with ThreadPoolExecutor(1) as pool:
            answer = pool.submit(retry)
            together.wait(10)
            deleted = delete_jobs(engine, KEEP)
            status = answer.result(10)
        assert (status, deleted) in ((200, 0), (404, 1))
        found = client.get(f"{URL}/{job_id}", headers=app)
        assert found.status_code == status
        if status == 200:
            assert found.json()["status"] in ("pending", "queued")
            finish_long_ago(engine, job_id)  # so that its key is free for the next round
            assert delete_jobs(engine, KEEP) == 1


def test_a_deleted_jobs_key_can_be_used_again(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    first = submit(client, app, payload=1).json()["id"]
    finish_long_ago(engine, first)
    assert submit(client, app, payload=1).status_code == 200
    assert submit(client, app, payload=2).status_code == 422
    assert delete_jobs(engine, KEEP) == 1
    second = submit(client, app, payload=2)
    assert second.status_code == 201
    assert second.json()["id"] != first


def test_a_repeat_waits_for_a_deletion_and_then_creates_a_job(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    first = submit(client, app).json()["id"]
    with ThreadPoolExecutor(1) as pool:
        with engine.begin() as deleting:
            deleting.execute(delete(Job).where(Job.id == UUID(first)))
            repeat = pool.submit(submit, client, app)
            wait_until_blocked(engine)
        answer = repeat.result(10)
    assert answer.status_code == 201
    assert answer.json()["id"] != first


@pytest.mark.parametrize("step", ["insert_job", "get_job"])
def test_a_repeat_whose_original_disappears_halfway_creates_a_job(
    engine: Engine,
    client: TestClient,
    app: Headers,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    """After the insert has found the original, or after its hash was read."""
    first = submit(client, app).json()["id"]
    real = getattr(jobs, step)
    calls = []

    def vanish() -> None:
        with engine.begin() as connection:
            connection.execute(delete(Job).where(Job.id == UUID(first)))

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        calls.append(step)
        if len(calls) > 1:
            return real(*args, **kwargs)
        if step == "get_job":
            vanish()
            return real(*args, **kwargs)
        found = real(*args, **kwargs)
        vanish()
        return found

    monkeypatch.setattr(jobs, step, interrupted)
    answer = submit(client, app)
    assert answer.status_code == 201
    assert answer.json()["id"] != first
    assert calls


def test_the_scheduler_deletes_old_jobs_as_soon_as_it_starts(
    engine: Engine, add_job: AddJob, tmp_path: Path
) -> None:
    kept, _ = add_job(9), add_job(11)
    with scheduler(tmp_path / "log", TASKFLOW_JOB_RETENTION_DAYS="10"):
        wait_until(lambda: left(engine) == {kept}, "the old job was not deleted")


def test_with_0_nothing_is_deleted(engine: Engine, add_job: AddJob, tmp_path: Path) -> None:
    job_ids = {add_job(4000), add_job(31)}
    due = add_job(0, JobStatus.RETRYING)
    with scheduler(tmp_path / "log", TASKFLOW_JOB_RETENTION_DAYS="0"):
        wait_until(lambda: status_of(engine, due) != "retrying", "the scheduler did nothing")
        time.sleep(1)
        assert left(engine) == {*job_ids, due}


def status_of(engine: Engine, job_id: UUID) -> JobStatus | None:
    with engine.connect() as connection:
        return connection.scalar(select(Job.status).where(Job.id == job_id))


def test_a_deletion_that_fails_does_not_stop_the_rest(
    engine: Engine, add_job: AddJob, tmp_path: Path
) -> None:
    old = add_job(31)
    log = tmp_path / "log"
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE keeps_jobs (job_id uuid REFERENCES jobs (id))"))
        connection.execute(text("INSERT INTO keeps_jobs VALUES (:id)"), {"id": old})
    try:
        with scheduler(log):
            wait_until(lambda: "Deleting old jobs failed" in log.read_text(), "it did not fail")
            due, lost = add_job(0, JobStatus.RETRYING), add_job(0, JobStatus.RUNNING)
            with engine.begin() as connection:
                connection.execute(
                    update(Job)
                    .where(Job.id == lost)
                    .values(lease_expires_at=func.now() - timedelta(seconds=1))
                )
            wait_until(lambda: status_of(engine, due) == "queued", "no retry or dispatch")
            wait_until(lambda: status_of(engine, lost) == "failed", "no recovery")
        assert old in left(engine)  # the attempt is still there too
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE keeps_jobs"))


def names(engine: Engine, column: Any) -> set[Any]:
    with engine.connect() as connection:
        return set(connection.scalars(select(column)))


def test_which_workers_are_deleted(engine: Engine, add_job: AddJob, worker_id: UUID) -> None:
    add_job(1)  # by worker_id
    with engine.begin() as connection:
        connection.execute(
            update(Worker).values(
                last_seen_at=func.now() - timedelta(days=9), stopped_at=func.now(), host="has a job"
            )
        )
        for host, silent, stopping, stopped in (
            ("idle", 0, False, False),
            ("silent for 23 hours", 23, False, False),
            ("silent for 25 hours", 25, False, False),
            ("draining", 0, True, False),
            ("killed while draining", 25, True, False),
            ("stopped", 0, True, True),
        ):
            connection.execute(
                insert(Worker).values(
                    host=host,
                    slots=1,
                    started_at=func.now() - timedelta(days=90),
                    last_seen_at=func.now() - timedelta(hours=silent),
                    stopping_at=func.now() if stopping else None,
                    stopped_at=func.now() if stopped else None,
                )
            )
    assert delete_workers(engine) == 3
    alive = {"idle", "silent for 23 hours", "draining"}
    assert names(engine, Worker.host) == alive | {"has a job"}
    with engine.begin() as connection:
        connection.execute(delete(JobAttempt))
    assert delete_workers(engine) == 1
    assert names(engine, Worker.host) == alive


def test_a_worker_that_claims_a_job_meanwhile_is_kept(
    engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> None:
    """It was silent for a day, and claims a job after the query and before its lock."""
    job_id = UUID(add_jobs(engine, queue_id).pop())
    with engine.begin() as connection:
        connection.execute(update(Worker).values(last_seen_at=func.now() - timedelta(days=2)))

    def claim_first(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("DELETE FROM workers"):
            other = create_engine(engine.url)
            with other.begin() as connection:  # what a claim that has just committed leaves
                connection.execute(text("SET LOCAL session_replication_role = replica"))
                connection.execute(
                    insert(JobAttempt).values(
                        job_id=job_id, attempt=1, worker_id=worker_id, ready_at=func.now()
                    )
                )
            other.dispose()

    event.listen(engine, "before_cursor_execute", claim_first)
    try:
        assert delete_workers(engine) == 0
    finally:
        event.remove(engine, "before_cursor_execute", claim_first)
    assert names(engine, Worker.id) == {worker_id}


def test_old_sessions_counters_and_audit_records_are_deleted(engine: Engine) -> None:
    with engine.begin() as connection:
        for name, session_ends_in, window_began, recorded in (
            ("old", -1, 16, 366),
            ("new", 1, 14, 364),
        ):
            connection.execute(
                insert(AdminSession).values(
                    token_hash=name.encode(),
                    csrf_token="c",  # noqa: S106
                    password_fingerprint=b"p",
                    expires_at=func.now() + timedelta(minutes=session_ends_in),
                )
            )
            connection.execute(
                insert(LoginThrottle).values(
                    key=name,
                    attempts=5,
                    window_started_at=func.now() - timedelta(minutes=window_began),
                )
            )
            connection.execute(
                insert(AuditRecord).values(
                    actor="cli",
                    action=name,
                    target="t",
                    created_at=func.now() - timedelta(days=recorded),
                )
            )
    for delete_old, column, kept in (
        (delete_sessions, AdminSession.token_hash, b"new"),
        (delete_sign_in_counters, LoginThrottle.key, "new"),
        (delete_audit_records, AuditRecord.action, "new"),
    ):
        assert delete_old(engine) == 1
        assert names(engine, column) == {kept}
        assert delete_old(engine) == 0


def test_the_scheduler_deletes_every_kind_of_old_record(
    engine: Engine, add_job: AddJob, tmp_path: Path
) -> None:
    """The worker goes in the same turn as its last job."""
    add_job(31)
    with engine.begin() as connection:
        connection.execute(update(Worker).values(stopped_at=func.now()))
        connection.execute(
            insert(AdminSession).values(
                token_hash=b"t",
                csrf_token="c",  # noqa: S106
                password_fingerprint=b"p",
                expires_at=func.now(),
            )
        )
        connection.execute(
            insert(LoginThrottle).values(
                key="overall", attempts=9, window_started_at=func.now() - timedelta(hours=1)
            )
        )
        connection.execute(
            insert(AuditRecord).values(
                actor="cli", action="a", target="t", created_at=func.now() - timedelta(days=400)
            )
        )
    columns = (Job.id, Worker.id, AdminSession.token_hash, LoginThrottle.key, AuditRecord.id)
    with scheduler(tmp_path / "log"):
        wait_until(
            lambda: not any(names(engine, column) for column in columns), "something was left"
        )
