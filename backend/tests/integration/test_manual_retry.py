from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from redis import Redis
from sqlalchemy import Engine, func, select, update

from taskflow.broker import ready
from taskflow.db.models import Job, JobAttempt
from taskflow.domain.states import FINISHED, JobStatus
from taskflow.engine.claim import claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import Outcome, finish

type Headers = dict[str, str]

URL = "/api/v1/jobs"
ERROR = Outcome(error_type="E", error_message="no")


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    headers = new_app()
    client.post("/api/v1/queues", headers=headers, json={"name": "q"})
    return headers


def submit(client: TestClient, app: Headers, max_retries: int = 0) -> UUID:
    body = {"queue": "q", "task": "t", "max_retries": max_retries}
    return UUID(client.post(URL, headers=app, json=body).json()["id"])


def retry(client: TestClient, app: Headers, job_id: UUID) -> Response:
    return client.post(f"{URL}/{job_id}/retry", headers=app)


def get(client: TestClient, app: Headers, job_id: UUID, path: str = "") -> dict[str, Any]:
    found: dict[str, Any] = client.get(f"{URL}/{job_id}{path}", headers=app).json()
    return found


def attempt(engine: Engine, worker_id: UUID, job_id: UUID, outcome: Outcome) -> JobStatus | None:
    """Run the job once, without waiting for its backoff."""
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.RETRYING)
            .values(status=JobStatus.QUEUED)
        )
    claimed = claim(engine, worker_id, job_id)
    assert claimed is not None
    return finish(engine, claimed, outcome)


def test_a_retried_job_gets_all_its_retries_again_and_keeps_its_history(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    job_id = submit(client, app, max_retries=1)
    assert [attempt(engine, worker_id, job_id, ERROR) for _ in range(2)] == ["retrying", "failed"]
    history = get(client, app, job_id, "/attempts")["items"]

    answer = retry(client, app, job_id)
    assert answer.status_code == 200
    job = answer.json()
    assert (job["status"], job["failure_count"], job["failure_reason"]) == ("pending", 0, None)
    assert (job["max_retries"], job["error_type"]) == (1, "E")
    assert get(client, app, job_id, "/attempts")["items"] == history

    assert [attempt(engine, worker_id, job_id, ERROR) for _ in range(2)] == ["retrying", "failed"]
    job = get(client, app, job_id)
    assert (job["failure_count"], job["failure_reason"]) == (2, "retries_exhausted")
    items = get(client, app, job_id, "/attempts")["items"]
    assert [item["attempt"] for item in items] == [1, 2, 3, 4]
    assert items[:2] == history


def test_the_finish_time_is_that_of_the_last_ending(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    job_id = submit(client, app)

    def times() -> list[datetime | None]:
        """When the job finished, then when each attempt did."""
        with engine.connect() as connection:
            return [
                connection.scalar(select(Job.finished_at).where(Job.id == job_id)),
                *connection.scalars(
                    select(JobAttempt.finished_at)
                    .where(JobAttempt.job_id == job_id)
                    .order_by(JobAttempt.attempt)
                ),
            ]

    assert times() == [None]
    attempt(engine, worker_id, job_id, ERROR)
    job, first = times()
    assert job == first is not None
    retry(client, app, job_id)
    assert times() == [None, first]
    attempt(engine, worker_id, job_id, Outcome("ok"))
    job, _, second = times()
    assert job == second != first


def test_a_permanent_failure_can_be_retried_by_hand(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    job_id = submit(client, app, max_retries=5)
    permanent = Outcome(error_type="E", error_message="no", retryable=False)
    assert attempt(engine, worker_id, job_id, permanent) == "failed"
    assert retry(client, app, job_id).status_code == 200
    assert attempt(engine, worker_id, job_id, Outcome("ok")) == "completed"
    job = get(client, app, job_id)
    assert (job["result"], job["error_type"], job["failure_reason"]) == ("ok", None, None)


def test_a_retried_job_waits_from_the_request(
    engine: Engine, redis: Redis, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    job_id = submit(client, app)
    attempt(engine, worker_id, job_id, ERROR)
    before = submit(client, app)
    requested = retry(client, app, job_id).json()["ready_at"]
    after = submit(client, app)
    assert get(client, app, before)["ready_at"] < requested < get(client, app, after)["ready_at"]

    while dispatch_batch(engine, redis):
        pass
    with engine.begin() as connection:
        # The API dispatches too. This waits for any rows it is still working on.
        queue_ids = connection.scalars(
            select(Job.queue_id).where(Job.id.in_([before, job_id, after])).with_for_update()
        ).all()
    waiting = redis.zrange(ready.key(queue_ids[0]), 0, -1)
    in_order = [str(each).encode() for each in (before, job_id, after)]
    # The job's first ID is still there, because this test claimed it without popping it. Its
    # score must not stay either.
    assert waiting == in_order

    claim(engine, worker_id, job_id)
    with engine.connect() as connection:
        second = connection.execute(
            select(JobAttempt.ready_at, JobAttempt.started_at).where(
                JobAttempt.job_id == job_id, JobAttempt.attempt == 2
            )
        ).one()
    assert get(client, app, job_id, "/attempts")["items"][1]["ready_at"] == requested
    assert 0 <= (second.started_at - second.ready_at).total_seconds() < 10


def test_of_two_requests_at_once_one_succeeds(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    for _ in range(20):
        job_id = submit(client, app)
        attempt(engine, worker_id, job_id, ERROR)
        together = Barrier(2)

        def send(_: int) -> int:
            together.wait(10)  # noqa: B023
            return retry(client, app, job_id).status_code  # noqa: B023

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(send, range(2))) == [200, 409]


@pytest.mark.parametrize("status", [status for status in JobStatus if status != "failed"])
def test_only_a_failed_job_can_be_retried(
    engine: Engine, client: TestClient, app: Headers, status: JobStatus
) -> None:
    job_id = submit(client, app)
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(status=status, finished_at=func.now() if status in FINISHED else None)
        )
    answer = retry(client, app, job_id)
    assert answer.status_code == 409
    assert answer.json()["error"]["code"] == "conflict"
    now = get(client, app, job_id)["status"]
    assert now == status or (status, now) == ("pending", "queued")  # dispatched meanwhile


def test_another_applications_job_looks_missing(
    engine: Engine,
    client: TestClient,
    app: Headers,
    new_app: Callable[[], Headers],
    worker_id: UUID,
) -> None:
    job_id, outsider = submit(client, app), new_app()
    attempt(engine, worker_id, job_id, ERROR)
    theirs, missing = retry(client, outsider, job_id), retry(client, outsider, uuid4())
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert get(client, app, job_id)["status"] == "failed"
