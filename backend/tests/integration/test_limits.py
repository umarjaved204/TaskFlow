"""Concurrency limits and score order, with real handlers and through the API."""

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Thread
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, func, select, update

from taskflow.broker import ready
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.db.models import Job, Queue
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import ClaimRefusedError, claim, renew
from taskflow.engine.dispatch import dispatch_queue
from taskflow.engine.finish import Outcome, finish
from taskflow.worker.child import Child
from taskflow.worker.lease import Heartbeat
from taskflow.worker.slot import Slot

type AddJobs = Callable[..., set[str]]
type RunAll = Callable[[int], float]

HANDLERS = Path(__file__).parents[1] / "handlers"


@pytest.fixture
def run_all(queue_id: UUID, worker_id: UUID, monkeypatch: pytest.MonkeyPatch) -> Iterator[RunAll]:
    """A function that works through the queue with this many slots and returns the seconds taken.

    It dispatches once. After that, only the slots do, because no scheduler is running.
    """
    monkeypatch.syspath_prepend(HANDLERS)
    engine = connect_postgres(Settings(), pool_size=10)
    redis = connect_redis(Settings(), socket_timeout=ready.POP_SECONDS + 5)
    children: list[Child] = []

    def run(slots: int) -> float:
        children.extend(Child(["sample_handlers"], worker_id) for _ in range(slots))
        deadline = time.monotonic() + 30
        for child in children:
            while not child.wait_until_ready():  # it gives up early, for a slot to try again
                assert time.monotonic() < deadline
        skip_until: dict[UUID, float] = {}
        deadline = time.monotonic() + 60
        unfinished = select(func.count()).where(
            Job.queue_id == queue_id, Job.status != JobStatus.COMPLETED
        )

        def work(child: Child) -> None:
            slot = Slot(engine, redis, worker_id, child, Heartbeat(engine), skip_until=skip_until)
            while time.monotonic() < deadline:
                if slot.run_next([queue_id]) is None:
                    with engine.connect() as connection:
                        if not connection.scalar(unfinished):
                            return

        threads = [Thread(target=work, args=(child,), daemon=True) for child in children]
        dispatch_queue(engine, redis, queue_id)
        started = time.monotonic()
        for thread in threads:
            thread.start()
        while time.monotonic() < deadline:
            with engine.connect() as connection:
                if not connection.scalar(unfinished):
                    break
            time.sleep(0.05)
        took = time.monotonic() - started
        for thread in threads:
            thread.join(15)
        with engine.connect() as connection:
            assert connection.scalar(unfinished) == 0
        return took

    yield run
    for child in children:
        child.kill()
    redis.close()
    engine.dispose()


def prepare(engine: Engine, queue_id: UUID, limit: int | None, seconds: float) -> None:
    """Limit the queue, and give its jobs mixed priorities and a handler that says when it ran."""
    with engine.begin() as connection:
        connection.execute(
            update(Queue).where(Queue.id == queue_id).values(concurrency_limit=limit)
        )
        ids = connection.scalars(select(Job.id).where(Job.queue_id == queue_id)).all()
        for number, job_id in enumerate(ids):
            connection.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(task="span", payload=seconds, priority=number * 7 % 10)
            )


def spans(engine: Engine, queue_id: UUID) -> list[list[float]]:
    """When each job's handler started and ended, best score first."""
    with engine.connect() as connection:
        query = select(Job.result).where(Job.queue_id == queue_id).order_by(Job.score, Job.id)
        return list(connection.scalars(query))


def test_eight_slots_never_run_more_than_three_jobs_at_once(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, run_all: RunAll
) -> None:
    add_jobs(engine, queue_id, 200)
    prepare(engine, queue_id, limit=3, seconds=0.05)
    # The first three are long enough to overlap even on a busy machine, so that 3 is reached.
    first = select(Job.id).where(Job.queue_id == queue_id).order_by(Job.score).limit(3)
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id.in_(first)).values(payload=2))
    run_all(8)
    ran = spans(engine, queue_id)
    assert len(ran) == 200
    events = sorted([(start, 1) for start, _ in ran] + [(end, -1) for _, end in ran])
    running = most = 0
    for _, change in events:
        running += change
        most = max(most, running)
    assert most == 3


def test_short_jobs_follow_each_other_at_once_and_in_score_order(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, run_all: RunAll
) -> None:
    for _ in range(20):  # one by one, so that no two have the same score
        add_jobs(engine, queue_id)
    prepare(engine, queue_id, limit=1, seconds=0)
    assert run_all(4) < 10  # at one per second, it would be 20
    starts = [start for start, _ in spans(engine, queue_id)]
    assert starts == sorted(starts)


def test_several_slots_start_a_mixed_backlog_in_score_order(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, run_all: RunAll
) -> None:
    add_jobs(engine, queue_id, 200)
    prepare(engine, queue_id, limit=None, seconds=0.05)
    run_all(4)
    starts = [start for start, _ in spans(engine, queue_id)]
    places = sorted(range(200), key=lambda number: starts[number])
    # Redis hands the IDs out in order, but a slot that is slow to start its job lets others pass.
    # In the order of submission, most jobs would be further away than this.
    assert max(abs(place - number) for place, number in enumerate(places)) <= 20


def test_changing_the_limit_through_the_api(
    engine: Engine,
    redis: Redis,
    client: TestClient,
    new_app: Callable[[], dict[str, str]],
    worker_id: UUID,
    add_jobs: AddJobs,
) -> None:
    app, url = new_app(), "/api/v1/queues"
    body = {"name": "q", "concurrency_limit": 3}
    assert client.post(url, headers=app, json=body).status_code == 201
    with engine.connect() as connection:
        queue_id = connection.scalars(select(Queue.id).order_by(Queue.id.desc()).limit(1)).one()

    def set_limit(limit: int | None) -> None:
        changed = client.patch(f"{url}/q", headers=app, json={"concurrency_limit": limit})
        assert changed.json()["concurrency_limit"] == limit

    def dispatched(count: int) -> bool:
        """Only the API dispatches here, and only when it is woken."""
        deadline = time.monotonic() + 5
        while (found := redis.zcard(ready.key(queue_id))) != count:
            if time.monotonic() > deadline:
                return bool(found == count)
            time.sleep(0.02)
        return True

    claims: list[Any] = [claim(engine, worker_id, UUID(i)) for i in add_jobs(engine, queue_id, 3)]
    waiting = add_jobs(engine, queue_id, 10)
    next_id = UUID(min(waiting))

    set_limit(1)
    assert len(renew(engine, claims)) == 3  # nothing that runs is stopped
    for mine in claims:
        with pytest.raises(ClaimRefusedError):  # 3, 2 and then 1 are running
            claim(engine, worker_id, next_id)
        finish(engine, mine, Outcome("ok"))
    assert claim(engine, worker_id, next_id) is not None
    assert redis.zcard(ready.key(queue_id)) == 0

    set_limit(5)
    assert dispatched(4)  # one is running
    set_limit(None)
    assert dispatched(9)
