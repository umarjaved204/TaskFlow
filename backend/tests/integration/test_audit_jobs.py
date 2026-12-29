from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from taskflow.domain.states import FINISHED

type Audit = Callable[[dict[str, str]], list[tuple[str, str, Any]]]


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], dict[str, str]]) -> dict[str, str]:
    """An application with a queue. Returns its headers."""
    headers = new_app()
    assert client.post("/api/v1/queues", json={"name": "q"}, headers=headers).status_code == 201
    return headers


def submit(client: TestClient, engine: Engine, app: dict[str, str], status: str) -> str:
    """Submit a job and put it in this state."""
    body = {"queue": "q", "task": "t", "payload": "secret-payload"}
    job_id: str = client.post("/api/v1/jobs", json=body, headers=app).json()["id"]
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE jobs SET status = :status,"
                " finished_at = CASE WHEN :finished THEN now() END WHERE id = :id"
            ),
            {"status": status, "finished": status in FINISHED, "id": job_id},
        )
    return job_id


@pytest.mark.parametrize("status", ["scheduled", "pending", "queued", "retrying", "running"])
def test_a_cancel_is_recorded_once(
    client: TestClient, engine: Engine, app: dict[str, str], audit: Audit, status: str
) -> None:
    job_id = submit(client, engine, app, status)
    url = f"/api/v1/jobs/{job_id}/cancel"
    with ThreadPoolExecutor(6) as pool:
        answers = {
            a.status_code for a in pool.map(lambda _: client.post(url, headers=app), "x" * 6)
        }
    assert answers == {202 if status == "running" else 200}
    assert audit(app)[1:] == [("job.cancel", f"job:{job_id}", None)]


def test_a_retry_is_recorded_and_refusals_are_not(
    client: TestClient, engine: Engine, app: dict[str, str], audit: Audit
) -> None:
    failed = submit(client, engine, app, "failed")
    completed = submit(client, engine, app, "completed")
    base = "/api/v1/jobs"
    missing = "00000000-0000-0000-0000-000000000000"
    for path, status in (
        (f"{failed}/cancel", 409),
        (f"{completed}/cancel", 409),
        (f"{completed}/retry", 409),
        (f"{missing}/cancel", 404),
        (f"{missing}/retry", 404),
        (f"{failed}/retry", 200),
        (f"{failed}/retry", 409),
    ):
        assert client.post(f"{base}/{path}", headers=app).status_code == status, path
    assert audit(app)[1:] == [("job.retry", f"job:{failed}", None)]


def test_a_job_does_not_change_if_that_cannot_be_recorded(
    client: TestClient,
    engine: Engine,
    app: dict[str, str],
    audit_blocked: Callable[[], Any],
) -> None:
    jobs = {
        submit(client, engine, app, "scheduled"): "cancel",
        submit(client, engine, app, "running"): "cancel",
        submit(client, engine, app, "failed"): "retry",
    }
    before = [client.get(f"/api/v1/jobs/{job_id}", headers=app).json() for job_id in jobs]
    with audit_blocked():
        for job_id, action in jobs.items():
            answer = client.post(f"/api/v1/jobs/{job_id}/{action}", headers=app)
            assert answer.status_code == 500
    assert [client.get(f"/api/v1/jobs/{j}", headers=app).json() for j in jobs] == before


def test_every_changing_route_is_recorded_except_submitting(
    client: TestClient, engine: Engine, app: dict[str, str], audit: Audit
) -> None:
    """Reads the routes from the app. A new one fails here until it is added below."""
    waiting, failed = (
        submit(client, engine, app, "scheduled"),
        submit(client, engine, app, "failed"),
    )
    schedule = {"name": "s", "cron": "0 9 * * *", "queue": "q", "task": "t"}
    calls: dict[tuple[str, str], Any] = {
        ("post", "/api/v1/queues"): {"name": "other"},
        ("patch", "/api/v1/queues/{name}"): {"max_retries": 1},
        ("post", "/api/v1/queues/{name}/pause"): None,
        ("post", "/api/v1/queues/{name}/resume"): None,
        ("post", "/api/v1/schedules"): schedule,
        ("post", "/api/v1/schedules/{name}/pause"): None,
        ("post", "/api/v1/schedules/{name}/resume"): None,
        ("delete", "/api/v1/schedules/{name}"): None,
        ("post", "/api/v1/jobs/{job_id}/cancel"): None,
        ("post", "/api/v1/jobs/{job_id}/retry"): None,
    }
    routes = {
        (method, path)
        for path, methods in client.get("/openapi.json").json()["paths"].items()
        for method in methods
        if path.startswith("/api/v1/") and method != "get"
    }
    assert routes == {*calls, ("post", "/api/v1/jobs")}
    for (method, path), body in calls.items():
        before = len(audit(app))
        name = "s" if "schedules" in path else "q"
        url = path.format(name=name, job_id=waiting if path.endswith("cancel") else failed)
        assert client.request(method, url, json=body, headers=app).is_success, path
        assert len(audit(app)) == before + 1, path
