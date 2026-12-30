"""What a demo visitor, who has no password, may do."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from taskflow.api.admin import auth, platform
from taskflow.api.admin.auth import AdminRoute, require_admin
from taskflow.api.app import create_app
from taskflow.domain.passwords import PasswordHash
from taskflow.services import activity
from taskflow.services.login_throttle import DEMO_ADDRESS_LIMIT, DEMO_OVERALL_LIMIT

PASSWORD = "correct horse battery"  # noqa: S105
ADMIN = "/api/admin/v1"
SESSION = f"{ADMIN}/session"
DEMO = f"{SESSION}/demo"
ORIGIN = {"Origin": "http://localhost:8000"}
APP = f"{ADMIN}/applications/{{application_id}}"
PUBLIC = {("post", SESSION), ("get", DEMO), ("post", DEMO)}
# Everything that a demo may do. Changing this list is a decision about what strangers can see.
ALLOWED = {
    ("get", SESSION),
    ("delete", SESSION),
    ("get", f"{ADMIN}/readiness"),
    ("get", f"{ADMIN}/overview"),
    ("get", f"{ADMIN}/analytics"),
    ("get", f"{ADMIN}/workers"),
    ("get", f"{ADMIN}/applications"),
    ("get", APP),
    ("get", f"{APP}/queues"),
    ("get", f"{APP}/queues/{{name}}"),
    ("get", f"{APP}/jobs"),
    ("get", f"{APP}/jobs/{{job_id}}"),
    ("get", f"{APP}/jobs/{{job_id}}/attempts"),
    ("get", f"{APP}/schedules"),
    ("get", f"{APP}/schedules/{{name}}"),
}


@pytest.fixture(autouse=True)
def clean(engine: Engine, redis: Redis, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKFLOW_ADMIN_PASSWORD_HASH", str(PasswordHash.create(PASSWORD, n=2)))
    monkeypatch.setenv("TASKFLOW_DEMO", "true")
    monkeypatch.setattr(platform, "_demo_results", {})
    redis.flushdb()
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE admin_sessions, login_throttle"))


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(), base_url="https://testserver") as client:
        yield client


@pytest.fixture
def demo(client: TestClient) -> TestClient:
    """A visitor, who also sends the right origin and CSRF token with every request."""
    start(client)
    return client


def start(client: TestClient) -> Any:
    client.headers.update(ORIGIN)
    started = client.post(DEMO)
    if started.status_code == 201:
        client.headers["X-CSRF-Token"] = started.json()["csrf_token"]
    return started


@pytest.fixture
def paths(engine: Engine, new_queue: Callable[[], UUID], add_jobs: Any) -> dict[str, str]:
    """Real values for the parts of a path, so that a refusal is not just a 404."""
    queue_id = new_queue()
    [job_id] = add_jobs(engine, queue_id)
    with engine.begin() as connection:
        application_id = connection.scalar(
            text("SELECT application_id FROM queues WHERE id = :id"), {"id": queue_id}
        )
        # As the queue: both are {name} in a path.
        connection.execute(
            text(
                "INSERT INTO schedules (application_id, queue_id, name, cron, timezone, task,"
                " payload, overlap, priority, next_run_at)"
                " VALUES (:app, :queue, 'q', '0 9 * * *', 'UTC', 't', '1', 'skip', 0,"
                " now() + interval '1 day')"
            ),
            {"app": application_id, "queue": queue_id},
        )
        connection.execute(
            text(
                "INSERT INTO api_keys (application_id, name, prefix, secret_hash)"
                " VALUES (:app, 'k', :prefix, 'x')"
            ),
            {"app": application_id, "prefix": uuid4().hex[:12]},
        )
        prefix = connection.scalar(
            text("SELECT prefix FROM api_keys WHERE application_id = :app"),
            {"app": application_id},
        )
    return {"application_id": application_id, "job_id": job_id, "name": "q", "prefix": prefix}


TABLES = (
    *("applications", "api_keys", "queues", "schedules", "audit_log", "admin_sessions"),
    *("login_throttle", "workers"),
)


def snapshot(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        found: dict[str, Any] = {
            table: connection.scalars(
                text(f"SELECT t::text FROM {table} t ORDER BY 1")  # noqa: S608
            ).all()
            for table in TABLES
        }
        # The dispatcher may be moving the job, which changes its status.
        found["jobs"] = connection.scalars(
            text("SELECT id::text || coalesce(cancel_requested_at::text, '') FROM jobs ORDER BY 1")
        ).all()
        return found


def test_every_admin_route_is_refused_unless_it_is_on_the_list(
    demo: TestClient, engine: Engine, paths: dict[str, str]
) -> None:
    """Reads the routes from the app, so that a new one cannot be forgotten."""
    routes = {
        (method, path)
        for path, methods in demo.get("/openapi.json").json()["paths"].items()
        for method in methods
        if path.startswith("/api/admin/") and (method, path) not in PUBLIC
    }
    assert routes >= ALLOWED
    refused = routes - ALLOWED
    assert {("get", f"{ADMIN}/audit"), ("get", f"{APP}/keys"), ("post", f"{APP}/keys")} <= refused
    before = snapshot(engine)
    for method, path in sorted(refused):
        # A valid body, so that nothing but the demo can be the reason.
        body = {} if method == "patch" else {"name": f"n-{uuid4()}"}
        answer = demo.request(method, path.format(**paths), json=body if method != "get" else None)
        assert answer.status_code == 403, (method, path, answer.text)
        assert "read-only" in answer.json()["error"]["message"]
    assert snapshot(engine) == before
    for method, path in sorted(ALLOWED - {("delete", SESSION)}):
        answer = demo.request(method, path.format(**paths))
        assert answer.status_code == 200, (method, path, answer.text)
        assert paths["prefix"] not in answer.text
    assert demo.delete(SESSION).status_code == 204
    assert demo.get(SESSION).status_code == 401


@pytest.mark.parametrize("route_class", [AdminRoute, None])
def test_a_route_that_nobody_decided_on_is_refused(
    demo: TestClient, route_class: type[AdminRoute] | None
) -> None:
    router = APIRouter(route_class=route_class) if route_class else APIRouter()

    @router.get("/new")
    def new() -> str:
        return "secret"

    demo.app.include_router(  # type: ignore[attr-defined]
        router, prefix=ADMIN, dependencies=[Depends(require_admin)]
    )
    refused = demo.get(f"{ADMIN}/new")
    assert refused.status_code == 403
    assert "secret" not in refused.text


def test_the_admin_can_still_do_everything(client: TestClient) -> None:
    client.headers.update(ORIGIN)
    started = client.post(SESSION, json={"password": PASSWORD})
    assert started.json()["read_only"] is False
    client.headers["X-CSRF-Token"] = started.json()["csrf_token"]
    created = client.post(f"{ADMIN}/applications", json={"name": f"app-{uuid4()}"})
    assert created.status_code == 201
    assert client.get(f"{ADMIN}/audit").status_code == 200


def test_a_demo_lasts_an_hour_and_leaves_no_audit_record(
    client: TestClient, engine: Engine
) -> None:
    count = text("SELECT count(*) FROM audit_log")
    with engine.connect() as connection:
        before = connection.scalar(count)
    assert client.get(DEMO).json() == {"available": True}  # the sign-in page asks this first
    started = start(client)
    assert started.status_code == 201
    assert started.json()["read_only"] is True
    for part in ("HttpOnly", "Secure", "SameSite=strict", "Path=/api/admin;", "Max-Age=3600"):
        assert part in started.headers["Set-Cookie"]
    with engine.connect() as connection:
        lifetime = connection.scalar(text("SELECT expires_at - created_at FROM admin_sessions"))
        assert lifetime is not None
        assert lifetime.total_seconds() == 3600
        assert connection.scalar(count) == before


def test_without_the_setting_there_is_no_demo_and_open_ones_end(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert demo.get(SESSION).status_code == 200
    monkeypatch.delenv("TASKFLOW_DEMO")
    with TestClient(create_app(), base_url="https://testserver") as off:  # the default
        off.cookies.update(dict(demo.cookies))
        assert off.get(SESSION).status_code == 401
        assert off.post(DEMO, headers=ORIGIN).status_code == 404
        assert off.get(DEMO).json() == {"available": False}


def test_a_demo_needs_the_origin_and_an_admin_password(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for headers in ({}, {"Origin": "https://evil.example"}):
        assert client.post(DEMO, headers=headers).status_code == 403
    monkeypatch.setenv("TASKFLOW_ADMIN_PASSWORD_HASH", "")
    with TestClient(create_app(), base_url="https://testserver") as without:
        assert without.post(DEMO, headers=ORIGIN).status_code == 503
        assert without.get(DEMO).json() == {"available": False}


def test_demos_are_limited_apart_from_signing_in(client: TestClient, engine: Engine) -> None:
    answers = [start(client).status_code for _ in range(DEMO_ADDRESS_LIMIT + 2)]
    assert answers == [201] * DEMO_ADDRESS_LIMIT + [429] * 2
    assert client.post(SESSION, json={"password": PASSWORD}).status_code == 201

    with engine.begin() as connection:  # as if many other addresses had come
        connection.execute(text("TRUNCATE login_throttle"))
        connection.execute(
            text("INSERT INTO login_throttle (key, attempts) VALUES ('demo:overall', :n)"),
            {"n": DEMO_OVERALL_LIMIT},
        )
    assert start(client).status_code == 429
    assert client.post(SESSION, json={"password": PASSWORD}).status_code == 201


def test_wrong_passwords_do_not_block_the_demo(client: TestClient) -> None:
    client.headers.update(ORIGIN)
    for _ in range(6):
        refused = client.post(SESSION, json={"password": "wrong"})
    assert refused.status_code == 429
    assert start(client).status_code == 201


def test_requests_of_all_demos_of_an_address_are_limited_and_the_admins_are_not(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch, redis: Redis
) -> None:
    monkeypatch.setattr("time.time", lambda: 60 * 1_000_000 + 20.5)
    monkeypatch.setattr(auth, "DEMO_REQUESTS_PER_MINUTE", 5)
    assert [demo.get(SESSION).status_code for _ in range(4)] == [200] * 4
    assert demo.get(f"{ADMIN}/audit").status_code == 403  # a refused one counts too
    refused = demo.get(SESSION)
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "40"
    assert start(demo).status_code == 201
    assert demo.get(SESSION).status_code == 429  # a new session does not help
    assert demo.post(SESSION, json={"password": PASSWORD}).status_code == 201
    assert demo.get(SESSION).status_code == 200


def test_demos_share_analytics_and_the_admin_gets_new_ones(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    worked_out = []
    analytics = activity.analytics

    def counting(session: Session, period: activity.Period) -> activity.Analytics:
        worked_out.append(period)
        return analytics(session, period)

    monkeypatch.setattr(activity, "analytics", counting)
    url = f"{ADMIN}/analytics"
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda _: demo.get(url), range(6)))
    assert {answer.status_code for answer in answers} == {200}
    assert len(worked_out) == 1
    demo.get(url, params={"period": "hour"})
    assert worked_out == ["day", "hour"]
    monkeypatch.setattr(platform, "DEMO_ANALYTICS_SECONDS", 0)
    demo.get(url)
    assert len(worked_out) == 3  # too old

    monkeypatch.setattr(platform, "DEMO_ANALYTICS_SECONDS", 30)
    demo.post(SESSION, json={"password": PASSWORD})
    for _ in range(2):
        assert demo.get(url).status_code == 200
    assert len(worked_out) == 5


def test_demos_do_not_queue_up_for_slow_analytics(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy = Lock()
    busy.acquire()
    monkeypatch.setattr(platform, "_demo_analytics_lock", busy)
    assert demo.get(f"{ADMIN}/analytics").status_code == 503


def test_a_demo_can_ask_for_analytics_less_often(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.time", lambda: 60 * 1_000_000 + 20.5)
    url = f"{ADMIN}/analytics"
    limit = auth.DEMO_ANALYTICS_PER_MINUTE
    assert [demo.get(url).status_code for _ in range(limit + 1)] == [200] * limit + [429]
    assert demo.get(f"{ADMIN}/overview").status_code == 200
    demo.post(SESSION, json={"password": PASSWORD})
    assert demo.get(url).status_code == 200  # the admin is not limited
