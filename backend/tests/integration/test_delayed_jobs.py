"""Jobs submitted with a run time."""

import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select

from taskflow.db.models import Job
from taskflow.engine.claim import claim

type Headers = dict[str, str]

URL = "/api/v1/jobs"


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    headers = new_app()
    client.post("/api/v1/queues", headers=headers, json={"name": "q"})
    return headers


def submit(client: TestClient, app: Headers, run_at: object) -> Response:
    return client.post(URL, headers=app, json={"queue": "q", "task": "t", "run_at": run_at})


def database_time(engine: Engine) -> datetime:
    with engine.connect() as connection:
        return connection.execute(select(func.now())).scalar_one()


def test_a_job_waits_for_its_time_by_the_database_clock(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    scheduler = subprocess.Popen([sys.executable, "-m", "taskflow.scheduler"])
    try:
        run_at = database_time(engine) + timedelta(seconds=6)
        created = submit(client, app, run_at.isoformat())
        assert created.status_code == 201
        job = created.json()
        job_id = UUID(job["id"])
        assert job["status"] == "scheduled"
        assert datetime.fromisoformat(job["ready_at"]) == run_at
        listed = client.get(URL, headers=app, params={"status": "scheduled"}).json()["items"]
        assert [item["id"] for item in listed] == [job["id"]]
        assert claim(engine, worker_id, job_id) is None  # even if a worker gets its ID

        waiting = select(Job.status, func.now().label("now")).where(Job.id == job_id)
        while True:
            with engine.connect() as connection:
                seen = connection.execute(waiting).one()
            if seen.status != "scheduled":
                break
            assert seen.now < run_at + timedelta(seconds=5)
            time.sleep(0.02)
        assert seen.now >= run_at
    finally:
        scheduler.terminate()
        scheduler.wait(10)
    assert claim(engine, worker_id, job_id) is not None
    [attempt] = client.get(f"{URL}/{job_id}/attempts", headers=app).json()["items"]
    assert datetime.fromisoformat(attempt["ready_at"]) == run_at  # waiting time counts from here


@pytest.mark.parametrize(
    "run_at", ["2020-01-01T00:00:00Z", "0001-01-01T00:00:00Z", None], ids=["old", "ancient", "null"]
)
def test_a_time_in_the_past_means_now(client: TestClient, app: Headers, run_at: str | None) -> None:
    job = submit(client, app, run_at).json()
    assert job["status"] == "pending"
    assert job["ready_at"] == job["created_at"]  # so an old date cannot jump the queue


@pytest.mark.parametrize(
    "run_at",
    [
        "2027-01-31T09:00:00",  # no offset
        "2027-01-31",
        "tomorrow",
        "",
        600,  # not "in ten minutes"
        "600",
        1.5,
        True,
        "0001-01-01T00:00:00+14:00",  # before the first year in UTC
        "9999-12-31T23:59:59-14:00",
    ],
)
def test_unclear_times_are_refused(client: TestClient, app: Headers, run_at: Any) -> None:
    response = submit(client, app, run_at)
    assert response.status_code == 422
    assert [detail["field"] for detail in response.json()["error"]["details"]] == ["body.run_at"]
    assert client.get(URL, headers=app).json()["items"] == []


def test_a_job_can_wait_for_at_most_365_days(client: TestClient, app: Headers) -> None:
    limit = datetime.now(UTC) + timedelta(days=365)
    allowed = submit(client, app, (limit - timedelta(minutes=1)).isoformat())
    refused = submit(client, app, (limit + timedelta(minutes=1)).isoformat())
    assert (allowed.status_code, refused.status_code) == (201, 422)
