from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

type Audit = Callable[[dict[str, str]], list[tuple[str, str, Any]]]

SCHEDULE = {"name": "s", "cron": "0 9 * * *", "queue": "q", "task": "t"}


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], dict[str, str]]) -> dict[str, str]:
    """An application with a queue. Returns its headers."""
    headers = new_app()
    assert client.post("/api/v1/queues", json={"name": "q"}, headers=headers).status_code == 201
    return headers


def test_records_name_the_application_and_the_key(
    client: TestClient, app: dict[str, str], engine: Engine
) -> None:
    prefix = app["Authorization"].removeprefix("Bearer tf_")[:12]
    with engine.connect() as connection:
        owner = connection.execute(
            text("SELECT application_id FROM api_keys WHERE prefix = :p"), {"p": prefix}
        ).scalar_one()
        records = connection.execute(
            text("SELECT action, actor FROM audit_log WHERE application_id = :id ORDER BY id"),
            {"id": owner},
        ).all()
    assert [tuple(record) for record in records] == [
        ("application.create", "test"),
        ("api_key.create", "test"),
        ("queue.create", f"api_key:{prefix}"),
    ]


def test_queue_changes_are_recorded_once_with_their_settings(
    client: TestClient, app: dict[str, str], audit: Audit
) -> None:
    url = "/api/v1/queues/q"
    client.patch(url, json={"concurrency_limit": 3, "retry_multiplier": 1.5}, headers=app)
    client.patch(url, json={"concurrency_limit": None}, headers=app)
    client.patch(url, json={}, headers=app)
    for action in ("pause", "pause", "resume", "resume"):
        assert client.post(f"{url}/{action}", headers=app).status_code == 200
    assert audit(app) == [
        (
            "queue.create",
            "queue:q",
            {
                "default_timeout_seconds": 300,
                "max_retries": 5,
                "retry_initial_delay_seconds": 5,
                "retry_multiplier": 2,
                "retry_max_delay_seconds": 900,
                "concurrency_limit": None,
            },
        ),
        ("queue.update", "queue:q", {"concurrency_limit": 3, "retry_multiplier": 1.5}),
        ("queue.update", "queue:q", {"concurrency_limit": None}),
        ("queue.pause", "queue:q", None),
        ("queue.resume", "queue:q", None),
    ]


def test_schedule_changes_are_recorded_once_without_the_payload(
    client: TestClient, app: dict[str, str], audit: Audit, engine: Engine
) -> None:
    body = {**SCHEDULE, "payload": {"card": "secret-payload"}, "priority": 2}
    assert client.post("/api/v1/schedules", json=body, headers=app).status_code == 201
    for action in ("pause", "pause", "resume", "resume"):
        assert client.post(f"/api/v1/schedules/s/{action}", headers=app).status_code == 200
    assert client.delete("/api/v1/schedules/s", headers=app).status_code == 204
    settings = {
        "queue": "q",
        "cron": "0 9 * * *",
        "timezone": "UTC",
        "task": "t",
        "timeout_seconds": None,
        "max_retries": None,
        "priority": 2,
        "overlap": "skip",
    }
    assert audit(app)[1:] == [
        ("schedule.create", "schedule:s", settings),
        ("schedule.pause", "schedule:s", None),
        ("schedule.resume", "schedule:s", None),
        ("schedule.delete", "schedule:s", None),
    ]
    with engine.connect() as connection:
        everything = " ".join(connection.scalars(text("SELECT audit_log::text FROM audit_log")))
    assert "secret-payload" not in everything


def test_refused_changes_leave_no_record(
    client: TestClient, app: dict[str, str], audit: Audit
) -> None:
    client.post("/api/v1/schedules", json=SCHEDULE, headers=app)
    before = audit(app)
    for method, path, body, status in (
        ("POST", "queues", {"name": "q"}, 409),
        ("POST", "queues", {"name": "NOT VALID"}, 422),
        ("PATCH", "queues/none", {"max_retries": 1}, 404),
        ("PATCH", "queues/q", {"max_retries": 99}, 422),
        ("POST", "queues/none/pause", None, 404),
        ("POST", "queues/none/resume", None, 404),
        ("POST", "schedules", SCHEDULE, 409),
        ("POST", "schedules", {**SCHEDULE, "name": "other", "queue": "none"}, 404),
        ("POST", "schedules/none/pause", None, 404),
        ("POST", "schedules/none/resume", None, 404),
        ("DELETE", "schedules/none", None, 404),
    ):
        answer = client.request(method, f"/api/v1/{path}", json=body, headers=app)
        assert answer.status_code == status, (method, path)
    assert audit(app) == before


@pytest.mark.parametrize("target", ["queues/q", "schedules/s"])
def test_pauses_sent_together_leave_one_record(
    client: TestClient, app: dict[str, str], audit: Audit, target: str
) -> None:
    client.post("/api/v1/schedules", json=SCHEDULE, headers=app)
    before = len(audit(app))
    for action in ("pause", "resume"):
        with ThreadPoolExecutor(8) as pool:
            answers = pool.map(
                lambda _, a=action: client.post(f"/api/v1/{target}/{a}", headers=app), range(8)
            )
            assert {answer.status_code for answer in answers} == {200}
    assert [action.split(".")[1] for action, _, _ in audit(app)[before:]] == ["pause", "resume"]


def test_a_change_is_undone_if_it_cannot_be_recorded(
    client: TestClient, app: dict[str, str], audit_blocked: Callable[[], Any]
) -> None:
    client.post("/api/v1/schedules", json=SCHEDULE, headers=app)
    urls = ("/api/v1/queues", "/api/v1/schedules")
    before = [client.get(url, headers=app).json() for url in urls]
    with audit_blocked():
        for method, path, body in (
            ("POST", "queues", {"name": "new"}),
            ("PATCH", "queues/q", {"max_retries": 1}),
            ("POST", "queues/q/pause", None),
            ("POST", "schedules", {**SCHEDULE, "name": "new"}),
            ("POST", "schedules/s/pause", None),
            ("DELETE", "schedules/s", None),
        ):
            answer = client.request(method, f"/api/v1/{path}", json=body, headers=app)
            assert answer.status_code == 500, (method, path)
    assert [client.get(url, headers=app).json() for url in urls] == before
