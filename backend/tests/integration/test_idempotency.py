import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session

from taskflow.api.v1.jobs import JobSubmit, _hash
from taskflow.db.models import Job
from taskflow.domain.states import JobStatus
from taskflow.services import jobs

type Headers = dict[str, str]

URL = "/api/v1/jobs"
BODY = {"queue": "q", "task": "t"}


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    headers = new_app()
    client.post("/api/v1/queues", headers=headers, json={"name": "q"})
    return headers


def submit(client: TestClient, app: Headers, key: str, **fields: Any) -> Response:
    return client.post(URL, headers={**app, "Idempotency-Key": key}, json={**BODY, **fields})


def count(client: TestClient, app: Headers) -> int:
    return len(client.get(URL, headers=app).json()["items"])


def test_a_repeat_returns_the_original_job_in_its_current_state(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    first = submit(client, app, "k", payload=[1])
    assert first.status_code == 201
    with engine.begin() as connection:
        connection.execute(
            update(Job)
            .where(Job.id == UUID(first.json()["id"]))
            .values(status=JobStatus.COMPLETED, finished_at=func.now(), result="done")
        )
    repeat = submit(client, app, "k", payload=[1])
    assert repeat.status_code == 200
    assert repeat.json() == {**first.json(), "status": "completed", "result": "done"}
    assert count(client, app) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"payload": 2},
        {"payload": 1.0},
        {"task": "u"},
        {"max_retries": 0},
        {"timeout_seconds": 9},
        {"priority": 1},
        {"run_at": "2026-01-01T00:00:00Z"},
    ],
    ids=str,
)
def test_a_different_body_is_refused(
    client: TestClient, app: Headers, fields: dict[str, Any]
) -> None:
    submit(client, app, "k", payload=1)
    reused = submit(client, app, "k", **{"payload": 1, **fields})
    assert reused.status_code == 422
    assert reused.json()["error"]["code"] == "idempotency_key_reused"
    assert count(client, app) == 1


def test_reordered_keys_and_spelled_out_defaults_still_match(
    client: TestClient, app: Headers
) -> None:
    headers = {**app, "Idempotency-Key": "k", "Content-Type": "application/json"}
    bodies = [
        b'{"queue": "q", "task": "t", "payload": {"a": {"x": 1, "y": 2}, "b": [1, 2]}}',
        b'{"payload":{"b":[1,2],"a":{"y":2,"x":1}},"max_retries":null,"priority":0,"run_at":null,"task":"t","queue":"q"}',
    ]
    answers = [client.post(URL, headers=headers, content=body) for body in bodies]
    assert [answer.status_code for answer in answers] == [201, 200]
    assert answers[0].json()["id"] == answers[1].json()["id"]


def test_the_same_moment_with_another_offset_still_matches(
    client: TestClient, app: Headers
) -> None:
    moment = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
    same = [
        moment.isoformat(),
        moment.isoformat().replace("+00:00", ".000Z"),
        moment.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),
    ]
    answers = [submit(client, app, "k", run_at=run_at) for run_at in same]
    assert [answer.status_code for answer in answers] == [201, 200, 200]
    later = submit(client, app, "k", run_at=(moment + timedelta(seconds=1)).isoformat())
    assert later.json()["error"]["code"] == "idempotency_key_reused"
    assert count(client, app) == 1


def test_the_hash_of_a_body_never_changes() -> None:
    """If this fails, repeats of jobs submitted before an upgrade would be refused."""
    body = JobSubmit(queue="q", task="t", payload={"b": 1.5, "a": "é"}, timeout_seconds=9)
    expected = "59dda0942fdf21e07ffb54412638697668ffc53b1e6ae6c06b48f9d90d4cbb53"
    assert _hash(body).hex() == expected


def test_twenty_requests_at_once_create_one_job(client: TestClient, app: Headers) -> None:
    together = Barrier(20)

    def send(_: int) -> Response:
        together.wait(10)
        return submit(client, app, "k")

    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(send, range(20)))
    assert sorted(answer.status_code for answer in answers) == [200] * 19 + [201]
    assert len({answer.json()["id"] for answer in answers}) == 1
    assert count(client, app) == 1


@pytest.mark.parametrize("commits", [True, False], ids=["commits", "rolls back"])
def test_a_repeat_waits_for_a_request_that_is_still_open(
    engine: Engine, client: TestClient, app: Headers, commits: bool
) -> None:
    earlier = submit(client, app, "other").json()["id"]
    blocked = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
    )
    with ThreadPoolExecutor(1) as pool, Session(engine) as session:
        application_id = session.scalars(
            select(Job.application_id).where(Job.id == UUID(earlier))
        ).one()
        row, created = jobs.submit_job(
            session,
            application_id,
            queue="q",
            task="t",
            payload=None,
            timeout_seconds=None,
            max_retries=None,
            idempotency_key="k",
            request_hash=_hash(JobSubmit(queue="q", task="t")),
        )
        assert created
        repeat = pool.submit(submit, client, app, "k")
        deadline = time.monotonic() + 10
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher:
            while not watcher.scalar(blocked):
                assert time.monotonic() < deadline, "the repeat did not wait"
                time.sleep(0.02)
        if commits:
            session.commit()
        else:
            session.rollback()
        answer = repeat.result(10)
    assert answer.status_code == (200 if commits else 201)
    assert (answer.json()["id"] == str(row.id)) == commits
    assert count(client, app) == 2


def test_two_applications_can_use_the_same_key(
    client: TestClient, app: Headers, new_app: Callable[[], Headers]
) -> None:
    other = new_app()
    client.post("/api/v1/queues", headers=other, json={"name": "q"})
    mine, theirs = submit(client, app, "k", payload=1), submit(client, other, "k", payload=2)
    assert (mine.status_code, theirs.status_code) == (201, 201)
    assert mine.json()["id"] != theirs.json()["id"]


def test_a_refused_request_does_not_use_up_its_key(client: TestClient, app: Headers) -> None:
    assert submit(client, app, "k", queue="later").status_code == 404
    client.post("/api/v1/queues", headers=app, json={"name": "later"})
    assert submit(client, app, "k", queue="later").status_code == 201


def test_without_a_key_every_request_creates_a_job(client: TestClient, app: Headers) -> None:
    answers = [client.post(URL, headers=app, json=BODY) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [201, 201]
    assert count(client, app) == 2


def test_which_keys_are_allowed(client: TestClient, app: Headers) -> None:
    for allowed in ("x" * 255, "a key ~!", str(uuid4())):
        assert submit(client, app, allowed).status_code == 201
    for refused in (b"", b"x" * 256, b"tab\there", b"caf\xc3\xa9"):
        headers = {**{k.encode(): v.encode() for k, v in app.items()}, b"Idempotency-Key": refused}
        answer = client.post(URL, headers=headers, json=BODY)
        assert answer.status_code == 422
        assert answer.json()["error"]["code"] == "validation_failed"
        assert answer.json()["error"]["details"][0]["field"] == "header.idempotency-key"
    assert count(client, app) == 3
