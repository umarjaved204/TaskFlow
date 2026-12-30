"""The admin routes for applications, keys, queues, jobs, schedules, workers and the audit log."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, text, update

from taskflow.api.app import create_app
from taskflow.db.models import Job
from taskflow.domain.passwords import PasswordHash
from taskflow.domain.states import FINISHED, JobStatus
from taskflow.services import activity

PASSWORD = "correct horse battery"  # noqa: S105
ADMIN = "/api/admin/v1"
APPS = f"{ADMIN}/applications"
MISSING = "00000000-0000-0000-0000-000000000000"

type App = tuple[str, dict[str, str]]


@pytest.fixture
def admin(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A client that is signed in and sends the CSRF token with every request."""
    monkeypatch.setenv("TASKFLOW_ADMIN_PASSWORD_HASH", str(PasswordHash.create(PASSWORD, n=2)))
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE admin_sessions, login_throttle"))
    with TestClient(create_app(), base_url="https://testserver") as client:
        client.headers["Origin"] = "http://localhost:8000"
        started = client.post(f"{ADMIN}/session", json={"password": PASSWORD})
        client.headers["X-CSRF-Token"] = started.json()["csrf_token"]
        yield client


@pytest.fixture
def new_filled_app(admin: TestClient) -> Callable[[], App]:
    """A function that creates an application through the admin API, with a queue, a schedule and
    a job. Returns its admin URL and the headers with its key."""

    def create() -> App:
        app = admin.post(APPS, json={"name": f"app-{uuid4()}"}).json()
        url = f"{APPS}/{app['id']}"
        key = admin.post(f"{url}/keys", json={"name": "k"}).json()["key"]
        headers = {"Authorization": f"Bearer {key}"}
        schedule = {"name": "s", "cron": "0 9 * * *", "queue": "q", "task": "t"}
        for path, body in (
            ("queues", {"name": "q"}),
            ("schedules", schedule),
            ("jobs", {"queue": "q", "task": "t", "payload": {"a": 1}}),
        ):
            assert admin.post(f"/api/v1/{path}", json=body, headers=headers).status_code == 201
        return url, headers

    return create


@pytest.fixture
def app(new_filled_app: Callable[[], App]) -> App:
    return new_filled_app()


def job_of(admin: TestClient, url: str) -> str:
    job_id: str = admin.get(f"{url}/jobs").json()["items"][0]["id"]
    return job_id


def routes(admin: TestClient, prefix: str) -> list[tuple[str, str]]:
    return [
        (method, path)
        for path, methods in admin.get("/openapi.json").json()["paths"].items()
        for method in methods
        if path.startswith(prefix)
    ]


def records(admin: TestClient, url: str) -> list[dict[str, Any]]:
    params: dict[str, str | int] = {"application_id": url.rsplit("/", 1)[1], "limit": 200}
    items: list[dict[str, Any]] = admin.get(f"{ADMIN}/audit", params=params).json()["items"]
    return items


def test_no_v1_route_accepts_the_session(admin: TestClient) -> None:
    # The cookie's path keeps a browser from sending it there. Send it anyway.
    headers = {"Cookie": f"taskflow_admin={admin.cookies['taskflow_admin']}"}
    found = routes(admin, "/api/v1/")
    assert len(found) > 10
    for method, path in found:
        assert admin.request(method, path, headers=headers).status_code == 401, (method, path)


def test_every_changing_route_needs_the_token_and_the_origin(admin: TestClient) -> None:
    changing = [
        (method, path)
        for method, path in routes(admin, f"{ADMIN}/")
        if method != "get"
        and (method, path) not in (("post", f"{ADMIN}/session"), ("post", f"{ADMIN}/session/demo"))
    ]
    assert len(changing) > 10
    for method, path in changing:
        for wrong in ({"X-CSRF-Token": ""}, {"Origin": "https://evil.example"}):
            assert admin.request(method, path, headers=wrong).status_code == 403, (method, path)


def test_the_admin_reads_what_the_application_reads(admin: TestClient, app: App) -> None:
    url, headers = app
    job = job_of(admin, url)
    for path in (
        "queues",
        "queues/q",
        "jobs",
        "jobs?queue=q&status=completed",
        "jobs?limit=1",
        f"jobs/{job}",
        f"jobs/{job}/attempts",
        "schedules",
        "schedules/s",
    ):
        answers = [admin.get(f"{url}/{path}"), admin.get(f"/api/v1/{path}", headers=headers)]
        assert [answer.status_code for answer in answers] == [200, 200], path
        bodies = [answer.json() for answer in answers]
        for body in bodies:
            for item in body.get("items", [body]):
                item.pop("status", None)  # the dispatcher may be moving the job
        if path == "queues":
            for item in bodies[0]["items"]:
                del item["waiting"], item["running"]  # only the admin sees these
        assert bodies[0] == bodies[1], path


def test_queues_count_the_jobs_that_wait_and_run(
    admin: TestClient, app: App, new_filled_app: Callable[[], App], engine: Engine
) -> None:
    url, headers = app
    new_filled_app()  # its queue has the same name, and a job
    admin.post("/api/v1/queues", json={"name": "empty"}, headers=headers)
    for status in JobStatus:
        body = {"queue": "q", "task": "t"}
        job = admin.post("/api/v1/jobs", json=body, headers=headers).json()["id"]
        with engine.begin() as connection:
            connection.execute(
                update(Job)
                .where(Job.id == job)
                .values(status=status, finished_at=func.now() if status in FINISHED else None)
            )
    found = admin.get(f"{url}/queues").json()["items"]
    assert [(queue["name"], queue["waiting"], queue["running"]) for queue in found] == [
        ("empty", 0, 0),
        ("q", 3, 1),  # one more was pending from the start
    ]


def test_each_action_works_and_is_recorded_once_as_the_admin(
    admin: TestClient, app: App, engine: Engine
) -> None:
    """Reads the routes from the app. A new one fails here until it is added below."""
    url, _ = app
    job = job_of(admin, url)
    prefix = admin.get(f"{url}/keys").json()["items"][0]["prefix"]

    def job_is(status: str) -> None:
        with engine.begin() as connection:
            connection.execute(
                update(Job)
                .where(Job.id == job)
                .values(status=status, finished_at=func.now() if status in FINISHED else None)
            )

    steps: list[tuple[str, str, Any, int, str]] = [
        ("patch", "/queues/{name}", {"max_retries": 1}, 200, "queue.update"),
        ("post", "/queues/{name}/pause", None, 200, "queue.pause"),
        ("post", "/queues/{name}/resume", None, 200, "queue.resume"),
        ("post", "/schedules/{name}/pause", None, 200, "schedule.pause"),
        ("post", "/schedules/{name}/resume", None, 200, "schedule.resume"),
        ("delete", "/schedules/{name}", None, 204, "schedule.delete"),
        ("post", "/jobs/{job_id}/retry", None, 200, "job.retry"),
        ("post", "/jobs/{job_id}/cancel", None, 202, "job.cancel"),
        ("post", "/keys", {"name": "second"}, 201, "api_key.create"),
        ("post", "/keys/{prefix}/revoke", None, 204, "api_key.revoke"),
        ("post", "/disable", None, 200, "application.disable"),
        ("post", "/enable", None, 200, "application.enable"),
    ]
    under_app = f"{APPS}/{{application_id}}"
    expected = {(method, under_app + path) for method, path, *_ in steps}
    assert expected == {r for r in routes(admin, under_app) if r[0] != "get"}

    for method, path, body, status, action in steps:
        before = len(records(admin, url))
        if action == "job.retry":
            job_is("failed")
        if action == "job.cancel":
            job_is("running")
        name = "s" if "schedules" in path else "q"
        target = url + path.format(name=name, job_id=job, prefix=prefix)
        assert admin.request(method, target, json=body).status_code == status, path
        after = records(admin, url)
        assert len(after) == before + 1, path
        assert (after[0]["action"], after[0]["actor"]) == (action, "admin")


def test_repeating_and_refused_actions_leave_no_record(admin: TestClient, app: App) -> None:
    url, _ = app
    admin.post(f"{url}/disable")
    before = records(admin, url)
    assert admin.post(f"{url}/disable").status_code == 200
    assert admin.post(f"{url}/queues/none/pause").status_code == 404
    assert admin.post(f"{url}/jobs/{MISSING}/cancel").status_code == 404
    assert admin.post(f"{url}/jobs/{job_of(admin, url)}/retry").status_code == 409
    assert admin.post(f"{url}/keys/0123456789ab/revoke").status_code == 404
    assert records(admin, url) == before


def test_only_application_names_cannot_have_a_slash(admin: TestClient, app: App) -> None:
    refused = admin.post(APPS, json={"name": "a/b"})
    assert refused.status_code == 422
    assert "comma or a slash" in refused.json()["error"]["details"][0]["message"]
    assert admin.post(f"{app[0]}/keys", json={"name": "ci/cd"}).status_code == 201


def test_an_action_that_cannot_be_recorded_does_not_happen(
    admin: TestClient, app: App, audit_blocked: Callable[[], AbstractContextManager[None]]
) -> None:
    url, _ = app
    name = f"app-{uuid4()}"
    with audit_blocked():
        for path, body in (
            (f"{url}/disable", None),
            (f"{url}/keys", {"name": "second"}),
            (f"{url}/queues/q/pause", None),
            (APPS, {"name": name}),
        ):
            failed = admin.post(path, json=body)
            assert failed.status_code == 500
            assert failed.headers["Cache-Control"] == "no-store"
    assert admin.get(url).json()["disabled_at"] is None
    assert len(admin.get(f"{url}/keys").json()["items"]) == 1
    assert admin.get(f"{url}/queues/q").json()["paused_at"] is None
    assert admin.post(APPS, json={"name": name}).status_code == 201


def test_nothing_is_found_under_another_application(
    admin: TestClient, app: App, new_filled_app: Callable[[], App]
) -> None:
    url, headers = app
    other, _ = new_filled_app()
    job = job_of(admin, url)
    prefix = headers["Authorization"].removeprefix("Bearer tf_")[:12]
    for method, path in (
        ("GET", f"jobs/{job}"),
        ("GET", f"jobs/{job}/attempts"),
        ("POST", f"jobs/{job}/cancel"),
        ("POST", f"jobs/{job}/retry"),
        ("POST", f"keys/{prefix}/revoke"),
    ):
        assert admin.request(method, f"{other}/{path}").status_code == 404, path
    assert admin.get("/api/v1/queues", headers=headers).status_code == 200  # the key still works
    for path in ("", "/queues", "/jobs", "/schedules", "/keys"):
        assert admin.get(f"{APPS}/{MISSING}{path}").status_code == 404, path
    assert admin.post(f"{APPS}/{MISSING}/disable").status_code == 404


def test_a_key_is_shown_once_and_works_until_it_is_revoked(admin: TestClient, app: App) -> None:
    url, _ = app
    created = admin.post(f"{url}/keys", json={"name": " laptop ", "expires_in_days": 30})
    assert created.status_code == 201
    key = created.json()["key"]
    headers = {"Authorization": f"Bearer {key}"}
    assert admin.get("/api/v1/queues", headers=headers).status_code == 200

    [newest, _] = admin.get(f"{url}/keys").json()["items"]
    assert (newest["name"], newest["prefix"]) == ("laptop", key[3:15])
    assert newest["expires_at"] is not None
    for path in (url, f"{url}/keys", APPS, f"{ADMIN}/audit"):
        text_ = admin.get(path).text
        assert key[16:] not in text_
        assert "secret" not in text_

    assert admin.post(f"{url}/keys/{key[3:15]}/revoke").status_code == 204
    assert admin.get("/api/v1/queues", headers=headers).status_code == 401
    assert admin.get(f"{url}/keys").json()["items"][0]["revoked_at"] is not None


def test_disabling_refuses_the_keys_until_enabling(admin: TestClient, app: App) -> None:
    url, headers = app
    assert admin.post(f"{url}/disable").json()["disabled_at"] is not None
    assert admin.get("/api/v1/queues", headers=headers).status_code == 401
    assert admin.get(f"{url}/jobs").status_code == 200  # the admin can still look
    assert admin.post(f"{url}/enable").json()["disabled_at"] is None
    assert admin.get("/api/v1/queues", headers=headers).status_code == 200


def test_bad_names_are_refused(admin: TestClient, app: App) -> None:
    url, _ = app
    for name in ("", "   ", "x" * 101, "line\nbreak", "nul\0"):
        assert admin.post(APPS, json={"name": name}).status_code == 422, name
        assert admin.post(f"{url}/keys", json={"name": name}).status_code == 422, name
    taken = admin.get(url).json()["name"]
    assert admin.post(APPS, json={"name": taken}).status_code == 409
    for days in (0, 3651):
        body = {"name": "k", "expires_in_days": days}
        assert admin.post(f"{url}/keys", json=body).status_code == 422


def test_lists_page_by_position(admin: TestClient, engine: Engine, app: App) -> None:
    url, _ = app
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))
        connection.execute(
            text("INSERT INTO workers (host, slots) SELECT 'w' || n, 1 FROM generate_series(1,5) n")
        )
    apps = [admin.post(APPS, json={"name": f"a{n}"}).json()["id"] for n in range(5)]
    url = f"{APPS}/{apps[0]}"
    for n in range(5):
        admin.post(f"{url}/keys", json={"name": f"k{n}"})

    def walk(path: str, field: str) -> list[Any]:
        seen, params = [], {"limit": 2}
        while True:
            page = admin.get(path, params=params).json()
            assert len(page["items"]) <= 2
            seen += [item[field] for item in page["items"]]
            if page["next_cursor"] is None:
                return seen
            params = {"limit": 2, "cursor": page["next_cursor"]}

    assert walk(APPS, "id") == apps[::-1]
    assert walk(f"{url}/keys", "name") == ["k4", "k3", "k2", "k1", "k0"]
    assert walk(f"{ADMIN}/workers", "host") == ["w5", "w4", "w3", "w2", "w1"]
    audit = walk(f"{ADMIN}/audit", "action")
    assert audit == ["api_key.create"] * 5 + ["application.create"] * 5
    for path in (APPS, f"{url}/keys", f"{ADMIN}/workers", f"{ADMIN}/audit"):
        assert admin.get(path, params={"limit": 201}).status_code == 422


def test_workers_and_audit_records_are_described(
    admin: TestClient, app: App, worker_id: object
) -> None:
    url, _ = app
    worker = admin.get(f"{ADMIN}/workers").json()["items"][0]
    assert worker["id"] == str(worker_id)
    assert (worker["host"], worker["state"], worker["busy"], worker["slots"]) == (
        "test",
        "active",
        0,
        1,
    )
    assert worker["jobs"] == []
    admin.patch(f"{url}/queues/q", json={"concurrency_limit": None})
    newest = records(admin, url)[0]
    assert newest["settings"] == {"concurrency_limit": None}
    assert newest["target"] == "queue:q"
    assert newest["application"] == admin.get(url).json()["name"]


def test_activity_is_described(admin: TestClient, engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))
    assert admin.get(f"{ADMIN}/overview").json() == {
        "unfinished": dict.fromkeys(["scheduled", "pending", "queued", "running", "retrying"], 0),
        "completed": 0,
        "failed": 0,
        "workers": 0,
        "busy": 0,
        "slots": 0,
    }
    for period, buckets in (("hour", 12), ("day", 24), ("week", 7)):
        found = admin.get(f"{ADMIN}/analytics", params={"period": period}).json()
        assert found["total"] == {
            "completed": 0,
            "failed": 0,
            "waiting_median": None,
            "waiting_p95": None,
            "running_median": None,
            "running_p95": None,
        }
        assert [bucket["completed"] for bucket in found["buckets"]] == [0] * buckets
    assert admin.get(f"{ADMIN}/analytics", params={"period": "year"}).status_code == 422


def test_analytics_give_up_after_a_while(
    admin: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert activity.ANALYTICS_TIMEOUT_MS == 5000
    monkeypatch.setattr(activity, "ANALYTICS_TIMEOUT_MS", 200)
    with engine.begin() as connection:
        connection.execute(text("LOCK TABLE job_attempts"))
        answer = admin.get(f"{ADMIN}/analytics")
    assert answer.status_code == 503
    assert answer.json()["error"]["message"] == "The analytics took too long to work out."
    assert admin.get(f"{ADMIN}/analytics").status_code == 200


def test_admin_answers_are_never_cached(admin: TestClient, app: App) -> None:
    url, headers = app
    for path, status in (
        (url, 200),
        (f"{url}/jobs", 200),
        (f"{ADMIN}/session", 200),
        (f"{APPS}/{MISSING}", 404),
        (f"{APPS}/x", 422),
        (f"{ADMIN}/none", 404),
    ):
        answer = admin.get(path)
        assert answer.status_code == status
        assert answer.headers["Cache-Control"] == "no-store", path
    admin.cookies.clear()
    assert admin.get(url).status_code == 401
    assert admin.get(url).headers["Cache-Control"] == "no-store"
    assert "Cache-Control" not in admin.get("/api/v1/queues", headers=headers).headers
