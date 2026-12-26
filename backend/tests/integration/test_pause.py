"""Pausing a queue through the API while workers claim jobs from it."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, func, select, text

from taskflow.broker import ready
from taskflow.db.models import Job, JobAttempt, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import ClaimRefusedError, claim, renew
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.finish import Outcome, finish

type Headers = dict[str, str]
type AddJobs = Callable[..., set[str]]

URL = "/api/v1/queues/q"


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    headers = new_app()
    assert client.post("/api/v1/queues", headers=headers, json={"name": "q"}).status_code == 201
    return headers


@pytest.fixture
def queue_id(engine: Engine, app: Headers) -> UUID:
    """The queue that app has just created."""
    with engine.connect() as connection:
        return connection.scalars(select(Queue.id).order_by(Queue.id.desc()).limit(1)).one()


def started(engine: Engine, queue_id: UUID) -> int:
    with engine.connect() as connection:
        query = select(func.count()).select_from(JobAttempt).join(Job)
        return connection.scalar(query.where(Job.queue_id == queue_id)) or 0


def test_a_pause_is_prompt_and_final_while_eight_slots_keep_claiming(
    engine: Engine,
    client: TestClient,
    app: Headers,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    ids = [UUID(job_id) for job_id in add_jobs(engine, queue_id, 5000)]
    lock = Lock()

    def keep_claiming() -> bool:
        """Claim without a break until refused. False if the jobs ran out first."""
        while True:
            with lock:
                if not ids:
                    return False
                job_id = ids.pop()
            try:
                claim(engine, worker_id, job_id)
            except ClaimRefusedError:
                return True

    with ThreadPoolExecutor(8) as pool:
        slots = [pool.submit(keep_claiming) for _ in range(8)]
        deadline = time.monotonic() + 10
        while started(engine, queue_id) < 100:
            assert time.monotonic() < deadline
        sent = time.monotonic()
        assert client.post(f"{URL}/pause", headers=app).status_code == 200
        took = time.monotonic() - sent
        at_return = started(engine, queue_id)
        assert all(slot.result(10) for slot in slots)
    assert took < 1
    assert started(engine, queue_id) == at_return


def test_a_pause_waits_for_a_claim_that_has_begun(
    engine: Engine,
    client: TestClient,
    app: Headers,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    job_id = UUID(add_jobs(engine, queue_id).pop())
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )

    def wait_for_waiters(count: int) -> None:
        deadline = time.monotonic() + 10
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher:
            while (watcher.scalar(waiting) or 0) < count:
                assert time.monotonic() < deadline, f"fewer than {count} are waiting"
                time.sleep(0.02)

    with ThreadPoolExecutor(2) as pool:
        with engine.begin() as holder:  # stops the claim halfway, at the job's row
            holder.execute(select(Job.id).where(Job.id == job_id).with_for_update())
            claiming = pool.submit(claim, engine, worker_id, job_id)
            wait_for_waiters(1)
            pausing = pool.submit(client.post, f"{URL}/pause", headers=app)
            wait_for_waiters(2)
            assert not pausing.done()
        assert claiming.result(10) is not None
        assert pausing.result(10).status_code == 200


def test_running_jobs_carry_on_and_new_ones_are_accepted(
    engine: Engine,
    client: TestClient,
    app: Headers,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    mine = claim(engine, worker_id, UUID(add_jobs(engine, queue_id).pop()))
    assert mine is not None
    client.post(f"{URL}/pause", headers=app)
    assert renew(engine, [mine]) == {(mine.job_id, 1): False}
    assert finish(engine, mine, Outcome(result="done")) == JobStatus.COMPLETED
    submitted = client.post("/api/v1/jobs", headers=app, json={"queue": "q", "task": "t"})
    assert (submitted.status_code, submitted.json()["status"]) == (201, "pending")


def test_jobs_keep_their_order_through_a_pause(
    engine: Engine,
    redis: Redis,
    client: TestClient,
    app: Headers,
    queue_id: UUID,
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    ids = [add_jobs(engine, queue_id).pop() for _ in range(5)]
    while dispatch_batch(engine, redis):
        pass

    def in_redis() -> list[str]:
        members: Any = redis.zrange(ready.key(queue_id), 0, -1)
        return [member.decode() for member in members]

    assert in_redis() == ids
    client.post(f"{URL}/pause", headers=app)
    for job_id in (ids[2], ids[0]):  # two of them are popped and refused
        redis.zrem(ready.key(queue_id), job_id)
        with pytest.raises(ClaimRefusedError):
            claim(engine, worker_id, UUID(job_id))
    late = client.post("/api/v1/jobs", headers=app, json={"queue": "q", "task": "t"}).json()["id"]
    assert in_redis() == [ids[1], ids[3], ids[4]]
    client.post(f"{URL}/resume", headers=app)  # which also wakes the dispatcher
    deadline = time.monotonic() + 10
    while len(in_redis()) < 6:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert in_redis() == [*ids, late]
