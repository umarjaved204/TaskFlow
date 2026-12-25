import socket
import time
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from taskflow.api.app import create_app


def submit(client: TestClient, headers: dict[str, str]) -> str:
    """Submit a job and return its URL."""
    created = client.post("/api/v1/jobs", headers=headers, json={"queue": "q", "task": "t"})
    assert created.status_code == 201
    return f"/api/v1/jobs/{created.json()['id']}"


def test_a_submitted_job_is_dispatched_without_a_scheduler(
    client: TestClient, new_app: Callable[[], dict[str, str]]
) -> None:
    headers = new_app()
    client.post("/api/v1/queues", headers=headers, json={"name": "q"})
    url = submit(client, headers)
    deadline = time.monotonic() + 15
    while client.get(url, headers=headers).json()["status"] != "queued":
        assert time.monotonic() < deadline, "it was not dispatched within 15 seconds"
        time.sleep(0.05)


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port that accepts connections and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


@pytest.mark.parametrize("silent", [False, True], ids=["refused", "hanging"])
def test_submitting_is_quick_without_redis(
    new_app: Callable[[], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    silent_port: int,
    silent: bool,
) -> None:
    port = silent_port if silent else 1
    monkeypatch.setenv("TASKFLOW_REDIS_URL", f"redis://127.0.0.1:{port}/0")
    headers = new_app()
    with TestClient(create_app()) as client:
        client.post("/api/v1/queues", headers=headers, json={"name": "q"})
        submit(client, headers)  # wakes the dispatcher, which now waits up to 1 s for Redis
        started = time.monotonic()
        urls = [submit(client, headers) for _ in range(5)]
        assert time.monotonic() - started < 1
        time.sleep(1.2)  # long enough for the dispatcher to give up
        for url in urls:
            assert client.get(url, headers=headers).json()["status"] == "pending"
