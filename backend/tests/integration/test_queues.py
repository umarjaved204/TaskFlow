import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text

from taskflow.api.app import create_app
from taskflow.db.models import Application

type NewApp = Callable[[], dict[str, str]]

URL = "/api/v1/queues"


def names(client: TestClient, headers: dict[str, str]) -> list[str]:
    return [queue["name"] for queue in client.get(URL, headers=headers).json()["items"]]


def test_create_get_and_list(new_app: NewApp, client: TestClient) -> None:
    app = new_app()
    created = client.post(URL, headers=app, json={"name": "emails", "default_timeout_seconds": 60})
    assert created.status_code == 201
    assert created.json()["default_timeout_seconds"] == 60
    assert client.get(f"{URL}/emails", headers=app).json() == created.json()

    defaulted = client.post(URL, headers=app, json={"name": "a"})
    assert defaulted.json()["default_timeout_seconds"] == 300
    retries = {
        "max_retries": 5,
        "retry_initial_delay_seconds": 5,
        "retry_multiplier": 2,
        "retry_max_delay_seconds": 900,
    }
    assert retries.items() <= defaulted.json().items()
    chosen = {**retries, "max_retries": 0, "retry_multiplier": 1.5}
    custom = client.post(URL, headers=app, json={"name": "custom", **chosen})
    assert chosen.items() <= custom.json().items()
    assert client.get(f"{URL}/custom", headers=app).json() == custom.json()
    assert names(client, app) == ["a", "custom", "emails"]


def test_pause_and_resume_can_be_repeated(new_app: NewApp, client: TestClient) -> None:
    app, other = new_app(), new_app()
    created = client.post(URL, headers=app, json={"name": "q"}).json()
    assert created["paused_at"] is None
    first, again = (client.post(f"{URL}/q/pause", headers=app) for _ in range(2))
    assert (first.status_code, again.status_code) == (200, 200)
    assert first.json()["paused_at"]
    assert again.json() == first.json()  # the first one counts
    assert client.get(f"{URL}/q", headers=app).json() == first.json()
    for action in ("pause", "resume"):
        theirs = client.post(f"{URL}/q/{action}", headers=other)
        assert (theirs.status_code, theirs.json()["error"]["code"]) == (404, "not_found")
    assert client.get(f"{URL}/q", headers=app).json() == first.json()
    for _ in range(2):
        resumed = client.post(f"{URL}/q/resume", headers=app)
        assert (resumed.status_code, resumed.json()) == (200, created)


def test_a_duplicate_name_is_a_conflict_and_changes_nothing(
    new_app: NewApp, client: TestClient
) -> None:
    app = new_app()
    client.post(URL, headers=app, json={"name": "emails", "default_timeout_seconds": 60})
    again = client.post(URL, headers=app, json={"name": "emails", "default_timeout_seconds": 90})
    assert again.status_code == 409
    assert again.json() == {
        "error": {"code": "conflict", "message": "A queue named 'emails' already exists."}
    }
    assert client.get(f"{URL}/emails", headers=app).json()["default_timeout_seconds"] == 60


def test_only_one_of_many_simultaneous_creates_wins(new_app: NewApp, client: TestClient) -> None:
    app, barrier = new_app(), Barrier(8)

    def create(_: int) -> int:
        barrier.wait(timeout=10)
        return client.post(URL, headers=app, json={"name": "race"}).status_code

    with ThreadPoolExecutor(8) as pool:
        assert sorted(pool.map(create, range(8))) == [201] + [409] * 7
    assert names(client, app) == ["race"]


def test_simultaneous_creates_cannot_pass_the_limit(
    engine: Engine, new_app: NewApp, client: TestClient
) -> None:
    app = new_app()
    for number in range(19):  # one short of the default limit
        assert client.post(URL, headers=app, json={"name": f"q{number}"}).status_code == 201

    def create(number: int) -> tuple[int, str | None]:
        response = client.post(URL, headers=app, json={"name": f"race{number}"})
        return response.status_code, response.json().get("error", {}).get("code")

    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    newest = select(Application.id).order_by(Application.id.desc()).limit(1)
    with ThreadPoolExecutor(8) as pool:
        # Hold the application's row until all eight wait for it. Creates that counted without
        # locking it first would have counted 19 by then, and all of them would go through.
        with engine.begin() as holder, engine.connect() as watcher:
            holder.execute(newest.with_for_update())
            pending = pool.map(create, range(8))
            deadline = time.monotonic() + 10
            while watcher.scalar(waiting) != 8:
                watcher.rollback()  # activity is only refreshed in a new transaction
                assert time.monotonic() < deadline
                time.sleep(0.02)
        results = list(pending)
    assert results.count((201, None)) == 1
    assert results.count((409, "queue_limit_reached")) == 7
    assert len(names(client, app)) == 20


def test_the_limit_is_configurable_and_per_application(
    new_app: NewApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TASKFLOW_MAX_QUEUES_PER_APPLICATION", "1")
    app, other = new_app(), new_app()
    with TestClient(create_app()) as client:
        assert client.post(URL, headers=app, json={"name": "first"}).status_code == 201
        refused = client.post(URL, headers=app, json={"name": "second"})
        assert refused.status_code == 409
        assert refused.json() == {
            "error": {
                "code": "queue_limit_reached",
                "message": "An application can have at most 1 queue(s).",
            }
        }
        # A name that is taken is still reported as such.
        taken = client.post(URL, headers=app, json={"name": "first"})
        assert (taken.status_code, taken.json()["error"]["code"]) == (409, "conflict")
        assert client.post(URL, headers=other, json={"name": "first"}).status_code == 201
        assert names(client, app) == ["first"]


def test_another_applications_queue_is_invisible(new_app: NewApp, client: TestClient) -> None:
    app_a, app_b = new_app(), new_app()
    client.post(URL, headers=app_b, json={"name": "secret", "default_timeout_seconds": 60})

    theirs = client.get(f"{URL}/secret", headers=app_a)
    missing = client.get(f"{URL}/no-such-queue", headers=app_a)
    assert theirs.status_code == 404
    assert theirs.json() == missing.json()  # nothing reveals that the queue exists
    assert names(client, app_a) == []

    # Names are per application, so A can use the same one without touching B's.
    assert client.post(URL, headers=app_a, json={"name": "secret"}).status_code == 201
    assert client.get(f"{URL}/secret", headers=app_b).json()["default_timeout_seconds"] == 60


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "body.name"),
        ({"name": ""}, "body.name"),
        ({"name": "Has Capitals"}, "body.name"),
        ({"name": "a/b"}, "body.name"),
        ({"name": "trailing\n"}, "body.name"),
        ({"name": "nul\x00"}, "body.name"),
        ({"name": "x" * 64}, "body.name"),
        ({"name": "ok", "default_timeout_seconds": 0}, "body.default_timeout_seconds"),
        ({"name": "ok", "default_timeout_seconds": 3601}, "body.default_timeout_seconds"),
        ({"name": "ok", "max_retries": -1}, "body.max_retries"),
        ({"name": "ok", "max_retries": 21}, "body.max_retries"),
        ({"name": "ok", "retry_initial_delay_seconds": 0}, "body.retry_initial_delay_seconds"),
        ({"name": "ok", "retry_initial_delay_seconds": 3601}, "body.retry_initial_delay_seconds"),
        ({"name": "ok", "retry_multiplier": 0.9}, "body.retry_multiplier"),
        ({"name": "ok", "retry_multiplier": 10.1}, "body.retry_multiplier"),
        ({"name": "ok", "retry_multiplier": "nan"}, "body.retry_multiplier"),
        ({"name": "ok", "retry_max_delay_seconds": 0}, "body.retry_max_delay_seconds"),
        ({"name": "ok", "retry_max_delay_seconds": 86401}, "body.retry_max_delay_seconds"),
        ({"name": "ok", "default_timeout": 60}, "body.default_timeout"),
        ({"name": "ok", "application_id": "someone-else"}, "body.application_id"),
    ],
)
def test_invalid_queues_are_refused(
    new_app: NewApp, client: TestClient, body: dict[str, Any], field: str
) -> None:
    app = new_app()
    response = client.post(URL, headers=app, json=body)
    assert response.status_code == 422
    assert [detail["field"] for detail in response.json()["error"]["details"]] == [field]
    assert names(client, app) == []


def test_every_error_has_the_same_shape(new_app: NewApp, client: TestClient) -> None:
    app = new_app()
    client.post(URL, headers=app, json={"name": "taken"})
    responses = {
        "unauthorized": client.get(URL),
        "not_found": client.get(f"{URL}/missing", headers=app),
        "method_not_allowed": client.delete(URL, headers=app),
        "conflict": client.post(URL, headers=app, json={"name": "taken"}),
        "validation_failed": client.post(URL, headers=app, content="{not json"),
    }
    assert [r.status_code for r in responses.values()] == [401, 404, 405, 409, 422]
    for code, response in responses.items():
        assert set(response.json()) == {"error"}
        error = response.json()["error"]
        assert error["code"] == code
        assert error["message"]
        assert ("details" in error) == (code == "validation_failed")
    assert client.get("/no/such/path").json()["error"]["code"] == "not_found"
    assert responses["method_not_allowed"].headers["Allow"]


def test_rejected_input_is_not_sent_back(new_app: NewApp, client: TestClient) -> None:
    body = {"name": "ok", "default_timeout_seconds": "do-not-repeat-this"}
    response = client.post(URL, headers=new_app(), json=body)
    assert response.status_code == 422
    assert "do-not-repeat-this" not in response.text


def test_openapi_describes_the_endpoints(client: TestClient) -> None:
    create = client.get("/openapi.json").json()["paths"][URL]["post"]
    assert create["security"] == [{"HTTPBearer": []}]
    for status in ("401", "409", "422"):
        schema = create["responses"][status]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorBody"}
