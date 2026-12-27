import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text

from taskflow.api.app import create_app
from taskflow.db.models import Application
from taskflow.engine.claim import claim
from taskflow.engine.finish import Outcome, finish

type NewApp = Callable[[], dict[str, str]]

URL = "/api/v1/queues"

# Refused both when a queue is created and when it is changed.
INVALID_SETTINGS: list[tuple[str, Any]] = [
    ("default_timeout_seconds", 0),
    ("default_timeout_seconds", 3601),
    ("max_retries", -1),
    ("max_retries", 21),
    ("retry_initial_delay_seconds", 0),
    ("retry_initial_delay_seconds", 3601),
    ("retry_multiplier", 0.9),
    ("retry_multiplier", 10.1),
    ("retry_multiplier", "nan"),
    ("retry_max_delay_seconds", 0),
    ("retry_max_delay_seconds", 86401),
    ("concurrency_limit", 0),
    ("concurrency_limit", 1001),
    ("default_timeout", 60),
    ("application_id", "someone-else"),
]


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
        "concurrency_limit": None,
    }
    assert retries.items() <= defaulted.json().items()
    chosen = {**retries, "max_retries": 0, "retry_multiplier": 1.5, "concurrency_limit": 1000}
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


def test_an_update_changes_only_the_fields_that_are_sent(
    new_app: NewApp, client: TestClient
) -> None:
    app, other = new_app(), new_app()
    expected = client.post(URL, headers=app, json={"name": "q", "max_retries": 7}).json()
    bystander = client.post(URL, headers=app, json={"name": "bystander"}).json()
    changes: list[dict[str, Any]] = [
        {"default_timeout_seconds": 60},
        {"max_retries": 0},
        {"retry_initial_delay_seconds": 10, "retry_multiplier": 1.5},
        {"retry_max_delay_seconds": 86400},
        {"concurrency_limit": 3},
        {"max_retries": 1},  # leaves the limit alone
        {"concurrency_limit": None},
        {},
    ]
    for change in changes:
        expected |= change
        updated = client.patch(f"{URL}/q", headers=app, json=change)
        assert (updated.status_code, updated.json()) == (200, expected)
        assert client.get(f"{URL}/q", headers=app).json() == expected

    theirs = client.patch(f"{URL}/q", headers=other, json={"max_retries": 1})
    missing = client.patch(f"{URL}/missing", headers=app, json={"max_retries": 1})
    assert (theirs.status_code, missing.status_code) == (404, 404)
    assert theirs.json() == missing.json()
    assert client.get(f"{URL}/q", headers=app).json() == expected
    assert client.get(f"{URL}/bystander", headers=app).json() == bystander


@pytest.mark.parametrize(
    ("field", "value"),
    [*INVALID_SETTINGS, ("name", "renamed"), ("max_retries", None), ("paused_at", None)],
)
def test_an_invalid_update_changes_nothing(
    new_app: NewApp, client: TestClient, field: str, value: object
) -> None:
    app = new_app()
    created = client.post(URL, headers=app, json={"name": "q"}).json()
    # The valid field must not be stored either.
    valid = "retry_multiplier" if field != "retry_multiplier" else "max_retries"
    response = client.patch(f"{URL}/q", headers=app, json={valid: 3, field: value})
    assert response.status_code == 422
    assert [detail["field"] for detail in response.json()["error"]["details"]] == [f"body.{field}"]
    assert client.get(f"{URL}/q", headers=app).json() == created


def test_existing_jobs_keep_their_settings_but_use_new_delays(
    engine: Engine, new_app: NewApp, client: TestClient, worker_id: UUID
) -> None:
    app = new_app()
    client.post(URL, headers=app, json={"name": "q"})

    def submit() -> UUID:
        job = client.post("/api/v1/jobs", headers=app, json={"queue": "q", "task": "t"})
        return UUID(job.json()["id"])

    def settings(job_id: UUID) -> tuple[int, int]:
        job = client.get(f"/api/v1/jobs/{job_id}", headers=app).json()
        return job["timeout_seconds"], job["max_retries"]

    def fail(job_id: UUID) -> float:
        """Run the job, let it fail and return the wait before its first retry."""
        claimed = claim(engine, worker_id, job_id)
        assert claimed is not None
        assert finish(engine, claimed, Outcome(error_type="ValueError")) == "retrying"
        history = client.get(f"/api/v1/jobs/{job_id}/attempts", headers=app).json()["items"]
        return float(history[0]["retry_delay_seconds"])

    before, waiting = submit(), submit()
    assert 2.5 <= fail(before) <= 5
    change = {
        "default_timeout_seconds": 60,
        "max_retries": 1,
        "retry_initial_delay_seconds": 100,
    }
    assert client.patch(f"{URL}/q", headers=app, json=change).status_code == 200
    assert settings(before) == settings(waiting) == (300, 5)
    assert settings(submit()) == (60, 1)
    assert 50 <= fail(waiting) <= 100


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
        *(({"name": "ok", field: value}, f"body.{field}") for field, value in INVALID_SETTINGS),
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
