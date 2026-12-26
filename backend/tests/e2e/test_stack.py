"""Tests of the running Compose stack, over HTTP only. They start and stop its workers."""

import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx2 import Client

ROOT = Path(__file__).parents[3]


def compose(*args: str) -> str:
    return docker("compose", *args)


def docker(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def start_workers(count: int) -> set[str]:
    """Leave this many running, and return their host names, which are short container IDs."""
    compose(
        *("up", "--detach", "--wait", "--no-deps", "--no-recreate"),
        *("--scale", f"worker={count}", "worker"),
    )
    hosts = {container[:12] for container in compose("ps", "--quiet", "worker").split()}
    assert len(hosts) == count
    return hosts


@pytest.fixture(scope="module")
def api() -> Iterator[Client]:
    """A client for a new application with a queue called "q"."""
    name = f"e2e-{uuid4()}"
    admin = ("exec", "-T", "api", "python", "-m", "taskflow.admin")
    compose(*admin, "create-app", name)
    key = compose(*admin, "create-key", name, "e2e", "--expires-in-days", "1")
    with Client(
        base_url=f"http://{compose('port', 'api', '8000')}/api/v1",
        headers={"Authorization": f"Bearer {key}"},
        timeout=10,
    ) as client:
        assert (
            client.post("/queues", json={"name": "q", "retry_initial_delay_seconds": 1}).status_code
            == 201
        )
        yield client
    start_workers(1)


def submit(api: Client, task: str, payload: object, **fields: object) -> str:
    body = {"queue": "q", "task": task, "payload": payload, **fields}
    response = api.post("/jobs", json=body)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def wait_for(api: Client, job_id: str, *statuses: str) -> dict[str, Any]:
    deadline = time.monotonic() + 60
    while True:
        job: dict[str, Any] = api.get(f"/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        assert time.monotonic() < deadline, job
        time.sleep(0.1)


def test_a_job_runs_in_another_container(api: Client) -> None:
    [worker] = start_workers(1)
    job = wait_for(api, submit(api, "hello", {"name": "Ada"}), "completed", "failed")
    assert job["status"] == "completed", job
    assert job["result"] == {"greeting": "Hello, Ada!", "ran_on": worker}

    failed = wait_for(api, submit(api, "fail", None, max_retries=0), "completed", "failed")
    assert (failed["status"], failed["error_type"]) == ("failed", "ValueError")


def test_a_flaky_job_succeeds_on_its_third_attempt(api: Client) -> None:
    start_workers(1)
    job = wait_for(api, submit(api, "flaky", None), "completed", "failed")
    assert (job["status"], job["result"]) == ("completed", "It worked on attempt 3."), job
    assert (job["failure_count"], job["error_type"]) == (2, None)
    attempts = api.get(f"/jobs/{job['id']}/attempts").json()["items"]
    assert [attempt["outcome"] for attempt in attempts] == ["failed", "failed", "completed"]


def test_three_workers_run_300_jobs_once_each(api: Client) -> None:
    workers = start_workers(3)
    # Long enough that no worker can finish them all before the others join in.
    ids = [submit(api, "sleep", {"seconds": 0.2}) for _ in range(300)]
    jobs = [wait_for(api, job_id, "completed", "failed") for job_id in ids]
    assert {job["status"] for job in jobs} == {"completed"}
    assert {job["result"]["ran_on"] for job in jobs} == workers
    for job_id in ids:
        attempts = api.get(f"/jobs/{job_id}/attempts").json()["items"]
        assert [attempt["attempt"] for attempt in attempts] == [1]


def test_stopping_the_worker_lets_its_job_finish(api: Client) -> None:
    [worker] = start_workers(1)
    # Longer than the 10 s after which Docker kills a container by default.
    job_id = submit(api, "sleep", {"seconds": 15})
    wait_for(api, job_id, "running")
    compose("stop", "worker")
    job = api.get(f"/jobs/{job_id}").json()
    assert job["status"] == "completed", job
    assert job["result"]["ran_on"] == worker
    exit_code = compose("ps", "--all", "--format", "{{.ExitCode}}", "worker")
    assert exit_code == "0"


def test_an_idle_worker_stops_within_seconds(api: Client) -> None:
    start_workers(1)
    wait_for(api, submit(api, "hello", {"name": "Ada"}), "completed")
    started = time.monotonic()
    compose("stop", "worker")
    assert time.monotonic() - started < 10


def test_a_worker_can_be_stopped_while_it_starts(api: Client) -> None:
    compose("rm", "--stop", "--force", "worker")
    compose("create", "--no-recreate", "worker")
    container = compose("ps", "--all", "--quiet", "worker")
    for delay in (0, 0.2, 0.5):
        docker("start", container)
        time.sleep(delay)
        started = time.monotonic()
        docker("kill", "--signal", "TERM", container)  # quicker than compose stop
        # 143 is the default end by SIGTERM, before the worker has set up its own.
        assert docker("wait", container) in ("0", "143")
        assert time.monotonic() - started < 10
