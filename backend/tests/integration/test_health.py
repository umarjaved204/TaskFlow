import inspect

import pytest
from fastapi import APIRouter
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from taskflow.api import health
from taskflow.api.admin import applications, platform, resources
from taskflow.api.admin import session as admin_session
from taskflow.api.app import create_app
from taskflow.api.v1 import jobs, queues

# Nothing listens on port 1.
NO_POSTGRES = "postgresql+psycopg://u:p@127.0.0.1:1/x"
NO_REDIS = "redis://127.0.0.1:1/0"


def test_ready_when_postgres_and_redis_answer() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "postgres": "up", "redis": "up"}


def test_losing_redis_only_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKFLOW_REDIS_URL", NO_REDIS)
    with TestClient(create_app()) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "degraded", "postgres": "up", "redis": "down"}


def test_losing_postgres_is_unavailable_but_still_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKFLOW_DATABASE_URL", NO_POSTGRES)
    with TestClient(create_app()) as client:
        ready, alive = client.get("/readyz"), client.get("/healthz")
    assert ready.status_code == 503
    assert ready.json() == {"status": "unavailable", "postgres": "down", "redis": "up"}
    assert alive.status_code == 200


@pytest.mark.parametrize(
    "router",
    [
        health.router,
        queues.router,
        jobs.router,
        admin_session.sign_in_router,
        admin_session.router,
        applications.router,
        resources.router,
        platform.router,
    ],
)
def test_routes_are_plain_def(router: APIRouter) -> None:
    """Database calls are synchronous, so an async route would block the event loop."""
    routes = [route for route in router.routes if isinstance(route, APIRoute)]
    assert routes
    assert not [r.path for r in routes if inspect.iscoroutinefunction(r.endpoint)]
