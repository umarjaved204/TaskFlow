import io
import socket
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from taskflow.api.app import create_app
from taskflow.broker import outage
from taskflow.broker.rate_limit import count_request
from taskflow.config import Settings
from taskflow.connections import connect_redis
from taskflow.services.api_keys import create_key
from taskflow.services.applications import create_application

URL = "/api/v1/jobs"
JOB = {"queue": "q", "task": "t"}


@pytest.fixture
def limit_of_5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKFLOW_RATE_LIMIT_PER_MINUTE", "5")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Stops the limiter's clock, 20.5 s into a minute, and returns a function that moves it."""
    now = 60 * 1_000_000 + 20.5
    monkeypatch.setattr(time, "time", lambda: now)

    def move(seconds: float) -> None:
        nonlocal now
        now += seconds

    return move


def test_keys_share_a_limit_and_applications_do_not(
    limit_of_5: None,
    clock: Callable[[float], None],
    client: TestClient,
    engine: Engine,
    new_app: Callable[[], dict[str, str]],
) -> None:
    name = f"app-{uuid4()}"
    with Session(engine) as session, session.begin():
        create_application(session, name, actor="test")
        keys = [create_key(session, name, k, expires_at=None, actor="test") for k in "ab"]
    first, second = ({"Authorization": f"Bearer {key}"} for key in keys)
    # Pausing needs the application and the actor, and still counts once.
    client.post("/api/v1/queues", headers=first, json={"name": "q"})
    assert client.post("/api/v1/queues/q/pause", headers=second).status_code == 200
    assert client.post(URL, headers=first, json={}).status_code == 422
    assert client.get("/api/v1/schedules", headers=second).status_code == 200
    assert client.get(URL, headers=first).status_code == 200

    for headers in (first, second):
        refused = client.get(URL, headers=headers)
        assert refused.status_code == 429
        assert refused.headers["Retry-After"] == "40"
        assert refused.json() == {
            "error": {
                "code": "too_many_requests",
                "message": "The application sent more than 5 requests in this minute.",
            }
        }
    assert client.get(URL, headers=new_app()).status_code == 200
    assert client.get("/readyz").status_code == 200
    clock(40)
    assert client.get(URL, headers=first).status_code == 200


def test_requests_sent_together_cannot_pass_the_limit(
    redis: Redis, clock: Callable[[float], None]
) -> None:
    application_id = uuid4()
    with ThreadPoolExecutor(20) as pool:
        waits = list(pool.map(lambda _: count_request(redis, application_id, 30), range(200)))
    assert waits.count(0) == 30
    [key] = redis.keys(f"taskflow:requests:{application_id}:*")
    assert 0 < redis.ttl(key) <= 120


def test_a_refused_submission_leaves_its_idempotency_key_unused(
    limit_of_5: None,
    clock: Callable[[float], None],
    client: TestClient,
    new_app: Callable[[], dict[str, str]],
) -> None:
    app = new_app()
    client.post("/api/v1/queues", headers=app, json={"name": "q"})
    for _ in range(4):
        client.get(URL, headers=app)
    keyed = {**app, "Idempotency-Key": "k"}
    assert client.post(URL, headers=keyed, json=JOB).status_code == 429
    clock(60)
    assert client.get(URL, headers=app).json()["items"] == []
    # 201 and not 200, and another body is fine: the key was not used before.
    assert client.post(URL, headers=keyed, json={**JOB, "task": "u"}).status_code == 201


def test_0_turns_the_limit_off(
    client: TestClient, new_app: Callable[[], dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client.app.state.settings, "rate_limit_per_minute", 0)  # type: ignore[attr-defined]
    monkeypatch.setattr("taskflow.api.auth.count_request", lambda *_: 1)  # would refuse
    assert client.get(URL, headers=new_app()).status_code == 200


def test_only_the_first_request_is_slow_when_redis_hangs_and_the_limit_comes_back(
    new_app: Callable[[], dict[str, str]], monkeypatch: pytest.MonkeyPatch, output: io.StringIO
) -> None:
    app = new_app()
    monkeypatch.setattr(outage, "PAUSE_SECONDS", 0.5)
    works = connect_redis(Settings()).connection_pool.connection_kwargs
    with socket.create_server(("127.0.0.1", 0)) as silent:  # accepts, and never answers
        port = silent.getsockname()[1]
        monkeypatch.setenv("TASKFLOW_REDIS_URL", f"redis://127.0.0.1:{port}/0")
        monkeypatch.setenv("TASKFLOW_RATE_LIMIT_PER_MINUTE", "1")
        with TestClient(create_app()) as client:
            started = time.monotonic()
            assert client.get(URL, headers=app).status_code == 200
            assert time.monotonic() - started > 0.9  # so it did ask Redis
            started = time.monotonic()
            while time.monotonic() - started < 3:  # several pauses, and tries by the dispatcher
                asked = time.monotonic()
                assert client.get(URL, headers=app).status_code == 200
                assert time.monotonic() - asked < 0.5

            pool = client.app.state.redis.connection_pool  # type: ignore[attr-defined]
            pool.connection_kwargs = works
            pool.reset()  # or it would reuse the connection to the silent port
            while client.get(URL, headers=app).status_code != 429:
                assert time.monotonic() - started < 15, "the limit did not come back"
                time.sleep(0.05)
    assert output.getvalue().count("Redis failed") == 1
    assert output.getvalue().count("Redis is back") == 1
