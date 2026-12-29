from collections.abc import Callable
from datetime import timedelta
from threading import Barrier, Thread
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from redis import Redis
from sqlalchemy import Engine, func, select, update

from taskflow.broker import ready
from taskflow.db.models import Job
from taskflow.domain.states import FINISHED, JobStatus
from taskflow.engine.claim import Claim, claim
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import Outcome, finish
from taskflow.engine.promote import promote_batch
from taskflow.engine.reconcile import reconcile

type Headers = dict[str, str]

URL = "/api/v1/jobs"


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    headers = new_app()
    client.post("/api/v1/queues", headers=headers, json={"name": "q"})
    return headers


def submit(client: TestClient, app: Headers) -> UUID:
    return UUID(client.post(URL, headers=app, json={"queue": "q", "task": "t"}).json()["id"])


def cancel(client: TestClient, app: Headers, job_id: UUID) -> Response:
    return client.post(f"{URL}/{job_id}/cancel", headers=app)


def change(engine: Engine, job_id: UUID, **values: Any) -> None:
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == job_id).values(**values))


def start(engine: Engine, worker_id: UUID, job_id: UUID) -> Claim:
    claimed = claim(engine, worker_id, job_id)
    assert claimed is not None
    return claimed


@pytest.mark.parametrize(
    "status", [JobStatus.SCHEDULED, JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RETRYING]
)
def test_a_waiting_job_never_runs_after_a_cancel(
    engine: Engine,
    redis: Redis,
    client: TestClient,
    app: Headers,
    worker_id: UUID,
    status: JobStatus,
) -> None:
    job_id = submit(client, app)
    with engine.connect() as connection:
        queue_id = connection.scalars(select(Job.queue_id).where(Job.id == job_id)).one()
    change(engine, job_id, status=status, ready_at=func.now() - timedelta(seconds=1))
    answer = cancel(client, app, job_id)
    assert answer.status_code == 200
    assert answer.json()["status"] == "cancelled"
    assert answer.json()["cancel_requested_at"]

    ready.push(
        redis, [(job_id, queue_id, database_time(engine).timestamp())]
    )  # an ID that was left behind
    promote_batch(engine)
    dispatch_batch(engine, redis)
    reconcile(engine, redis)
    assert claim(engine, worker_id, job_id) is None
    after = client.get(f"{URL}/{job_id}", headers=app).json()
    assert after == answer.json()
    assert client.get(f"{URL}/{job_id}/attempts", headers=app).json()["items"] == []

    again = cancel(client, app, job_id)
    assert (again.status_code, again.json()) == (200, after)


def database_time(engine: Engine) -> Any:
    with engine.connect() as connection:
        return connection.scalar(select(func.now()))


def test_a_running_job_is_asked_to_stop_once(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    job_id = submit(client, app)
    assert client.get(f"{URL}/{job_id}", headers=app).json()["cancel_requested_at"] is None
    mine = start(engine, worker_id, job_id)
    first, second = cancel(client, app, job_id), cancel(client, app, job_id)
    assert (first.status_code, second.status_code) == (202, 202)
    assert first.json()["status"] == "running"
    assert first.json()["cancel_requested_at"]
    assert second.json() == first.json()

    finish(engine, mine, Outcome(error_type="E", error_message="no"))
    after = cancel(client, app, job_id)
    assert (after.status_code, after.json()["status"]) == (200, "cancelled")
    listed = client.get(URL, headers=app, params={"status": "cancelled"}).json()["items"]
    assert [job["id"] for job in listed] == [str(job_id)]
    [attempt] = client.get(f"{URL}/{job_id}/attempts", headers=app).json()["items"]
    assert (attempt["outcome"], attempt["error_type"]) == ("cancelled", "E")


@pytest.mark.parametrize("status", [JobStatus.COMPLETED, JobStatus.FAILED])
def test_a_job_that_is_over_cannot_be_cancelled(
    engine: Engine, client: TestClient, app: Headers, status: JobStatus
) -> None:
    job_id = submit(client, app)
    change(engine, job_id, status=status, finished_at=func.now() if status in FINISHED else None)
    before = client.get(f"{URL}/{job_id}", headers=app).json()
    answer = cancel(client, app, job_id)
    assert answer.status_code == 409
    assert answer.json()["error"] == {
        "code": "conflict",
        "message": f"The job has already {status}.",
    }
    assert client.get(f"{URL}/{job_id}", headers=app).json() == before


def test_another_applications_job_looks_missing(
    client: TestClient, app: Headers, new_app: Callable[[], Headers]
) -> None:
    job_id, outsider = submit(client, app), new_app()
    theirs, missing = cancel(client, outsider, job_id), cancel(client, outsider, uuid4())
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    job = client.get(f"{URL}/{job_id}", headers=app).json()
    assert job["status"] in ("pending", "queued")
    assert job["cancel_requested_at"] is None


def together(*actions: Callable[[], object]) -> None:
    """Run these in threads that are released at the same moment."""
    barrier = Barrier(len(actions))

    def run(action: Callable[[], object]) -> None:
        barrier.wait()
        action()

    threads = [Thread(target=run, args=(action,)) for action in actions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()


def test_if_a_cancel_meets_a_claim_the_job_is_cancelled_or_asked_to_stop(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    for _ in range(20):
        job_id = submit(client, app)
        claims: list[Claim | None] = []
        answers: list[Response] = []
        together(
            lambda: claims.append(claim(engine, worker_id, job_id)),  # noqa: B023
            lambda: answers.append(cancel(client, app, job_id)),  # noqa: B023
        )
        job = client.get(f"{URL}/{job_id}", headers=app).json()
        assert job["cancel_requested_at"]
        expected = ("cancelled", 200) if claims == [None] else ("running", 202)
        assert (job["status"], answers[0].status_code) == expected


def test_if_a_cancel_meets_a_result_the_job_stays_completed(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    for _ in range(20):
        job_id = submit(client, app)
        mine = start(engine, worker_id, job_id)
        answers: list[Response] = []
        together(
            lambda: finish(engine, mine, Outcome("ok")),  # noqa: B023
            lambda: answers.append(cancel(client, app, job_id)),  # noqa: B023
        )
        job = client.get(f"{URL}/{job_id}", headers=app).json()
        assert (job["status"], job["result"]) == ("completed", "ok")
        requested = job["cancel_requested_at"] is not None
        assert answers[0].status_code == (202 if requested else 409)
