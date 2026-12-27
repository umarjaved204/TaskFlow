import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select, text, update

from taskflow.api.app import create_app
from taskflow.db.models import Application, Schedule
from taskflow.domain.cron import next_run

type Headers = dict[str, str]

URL = "/api/v1/schedules"
BODY = {"name": "s", "queue": "q", "task": "t", "cron": "30 9 * * *"}


@pytest.fixture
def new_app_with_queue(client: TestClient, new_app: Callable[[], Headers]) -> Callable[[], Headers]:
    def create() -> Headers:
        headers = new_app()
        client.post("/api/v1/queues", headers=headers, json={"name": "q"})
        return headers

    return create


@pytest.fixture
def app(new_app_with_queue: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    return new_app_with_queue()


def create(client: TestClient, app: Headers, **fields: Any) -> Response:
    return client.post(URL, headers=app, json={**BODY, **fields})


def names(client: TestClient, app: Headers) -> list[str]:
    return [item["name"] for item in client.get(URL, headers=app).json()["items"]]


def database_time(engine: Engine) -> datetime:
    with engine.connect() as connection:
        return connection.execute(select(func.now())).scalar_one()


def test_create_get_and_list(engine: Engine, client: TestClient, app: Headers) -> None:
    created = create(client, app)
    assert created.status_code == 201
    schedule = created.json()
    next_at = next_run("30 9 * * *", "UTC", database_time(engine))
    assert datetime.fromisoformat(schedule.pop("next_run_at")) == next_at
    assert schedule.pop("created_at")
    assert schedule == {
        **BODY,
        "timezone": "UTC",
        "payload": None,
        "timeout_seconds": None,
        "max_retries": None,
        "priority": 0,
        "overlap": "skip",
        "paused_at": None,
    }
    assert client.get(f"{URL}/s", headers=app).json() == created.json()

    chosen = {
        "cron": "0 0 1 jan *",
        "timezone": "Asia/Kolkata",
        "payload": {"a": [1, None]},
        "timeout_seconds": 5,
        "max_retries": 0,
        "priority": 9,
        "overlap": "allow",
    }
    other = create(client, app, name="a", **chosen).json()
    assert chosen.items() <= other.items()
    assert f"{datetime.fromisoformat(other['next_run_at']):%m-%d %H:%M}" == "12-31 18:30"
    listed = client.get(URL, headers=app).json()["items"]
    without_payload = [
        {key: value for key, value in item.items() if key != "payload"}
        for item in (other, created.json())
    ]
    assert listed == without_payload
    assert create(client, app, name="spaces", cron="  0  0 * * * ").json()["cron"] == "0 0 * * *"


def test_a_name_is_taken_once_per_application(
    client: TestClient, app: Headers, new_app_with_queue: Callable[[], Headers]
) -> None:
    created = create(client, app).json()
    again = create(client, app, cron="0 0 * * *")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "conflict")
    assert client.get(f"{URL}/s", headers=app).json() == created
    assert create(client, new_app_with_queue()).status_code == 201


def test_a_paused_schedule_has_no_next_run_and_resumes_from_now(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    created = create(client, app).json()
    first, again = (client.post(f"{URL}/s/pause", headers=app) for _ in range(2))
    assert (first.status_code, first.json()["next_run_at"]) == (200, None)
    assert first.json()["paused_at"]
    assert again.json() == first.json()  # the first one counts
    resumed = client.post(f"{URL}/s/resume", headers=app)
    assert resumed.status_code == 200
    expected = next_run("30 9 * * *", "UTC", database_time(engine))
    assert datetime.fromisoformat(resumed.json()["next_run_at"]) == expected
    assert {**resumed.json(), "next_run_at": None} == {**created, "next_run_at": None}


def test_resuming_a_schedule_that_is_not_paused_does_not_skip_a_due_run(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    create(client, app)
    newest = select(Schedule.id).order_by(Schedule.id.desc()).limit(1).scalar_subquery()
    with engine.begin() as connection:
        connection.execute(
            update(Schedule)
            .where(Schedule.id == newest)
            .values(next_run_at=func.now() - timedelta(minutes=1))
        )
    before = client.get(f"{URL}/s", headers=app).json()
    assert datetime.fromisoformat(before["next_run_at"]) < datetime.now(UTC)
    assert client.post(f"{URL}/s/resume", headers=app).json() == before


def test_a_deleted_schedule_is_gone_and_its_name_is_free(client: TestClient, app: Headers) -> None:
    create(client, app)
    deleted = client.delete(f"{URL}/s", headers=app)
    assert (deleted.status_code, deleted.content) == (204, b"")
    assert client.delete(f"{URL}/s", headers=app).status_code == 404
    assert client.get(f"{URL}/s", headers=app).status_code == 404
    assert create(client, app).status_code == 201


def test_another_applications_schedule_and_queue_are_invisible(
    client: TestClient, app: Headers, new_app: Callable[[], Headers]
) -> None:
    created, outsider = create(client, app).json(), new_app()
    for method, path in (
        ("GET", ""),
        ("POST", "/pause"),
        ("POST", "/resume"),
        ("DELETE", ""),
    ):
        theirs = client.request(method, f"{URL}/s{path}", headers=outsider)
        missing = client.request(method, f"{URL}/no-such{path}", headers=outsider)
        assert theirs.status_code == missing.status_code == 404
        assert theirs.json() == missing.json()
    assert names(client, outsider) == []
    refused = create(client, outsider)  # the queue "q" belongs to the first application
    assert refused.status_code == 404
    assert refused.json()["error"]["message"] == "There is no such queue."
    assert client.get(f"{URL}/s", headers=app).json() == created


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cron", "nonsense"),
        ("cron", "0 0 30 2 *"),  # never comes due
        ("cron", "* * * * * *"),  # with seconds
        ("cron", "0 " * 100),
        ("cron", None),
        ("timezone", "Mars/Olympus"),
        ("timezone", "europe/berlin"),
        ("timezone", "Europe"),
        ("timezone", "../UTC"),
        ("timezone", ""),
        ("name", "Has Capitals"),
        ("priority", 10),
        ("overlap", "queue"),
        ("payload", "nul \0"),
        ("run_at", "2027-01-01T00:00:00Z"),
    ],
)
def test_invalid_schedules_are_refused(
    client: TestClient, app: Headers, field: str, value: object
) -> None:
    response = create(client, app, **{field: value})
    assert response.status_code == 422
    assert [detail["field"] for detail in response.json()["error"]["details"]] == [f"body.{field}"]
    assert names(client, app) == []


def test_a_large_payload_is_refused(client: TestClient, app: Headers) -> None:
    assert create(client, app, payload="x" * 256 * 1024).status_code == 413
    assert names(client, app) == []


def test_requests_sent_together_cannot_pass_the_limit(
    engine: Engine,
    new_app: Callable[[], Headers],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TASKFLOW_MAX_SCHEDULES_PER_APPLICATION", "3")
    app = new_app()
    newest = select(Application.id).order_by(Application.id.desc()).limit(1)
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    with TestClient(create_app()) as client, ThreadPoolExecutor(8) as pool:
        client.post("/api/v1/queues", headers=app, json={"name": "q"})
        for number in range(2):
            assert create(client, app, name=f"s{number}").status_code == 201
        # Hold the application's row until all eight wait for it. Requests that counted without
        # locking it first would have counted 2 by then, and all of them would go through.
        with engine.begin() as holder, engine.connect() as watcher:
            holder.execute(newest.with_for_update())
            pending = [pool.submit(create, client, app, name=f"race{n}") for n in range(8)]
            deadline = time.monotonic() + 10
            while watcher.scalar(waiting) != 8:
                watcher.rollback()  # activity is only refreshed in a new transaction
                assert time.monotonic() < deadline
                time.sleep(0.02)
        answers = [answer.result(10) for answer in pending]
        assert sorted(answer.status_code for answer in answers) == [201] + [409] * 7
        codes = {answer.json().get("error", {}).get("code") for answer in answers}
        assert codes == {None, "schedule_limit_reached"}
        assert len(names(client, app)) == 3
