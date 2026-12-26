"""Tests of the running Compose stack, over HTTP.

They start, stop, kill and pause its workers, and restart Redis and the scheduler.
"""

import subprocess
import time
from collections.abc import Callable, Iterator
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


def log_of(container: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", "logs", container],  # noqa: S607
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return done.stdout


def eventually(check: Callable[[], bool], seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, f"it did not happen within {seconds:g} seconds"
        time.sleep(0.2)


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
    deadline = time.monotonic() + 120  # a lost job is only noticed after up to 31 s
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


def start_job_on_one_of(api: Client, workers: set[str]) -> tuple[str, str, str]:
    """Start a job of 10 s. Return its ID, the worker that runs it and the other worker."""
    job_id = submit(api, "sleep", {"seconds": 10})
    wait_for(api, job_id, "running")
    eventually(lambda: any(job_id in log_of(worker) for worker in workers))
    [mine] = [worker for worker in workers if job_id in log_of(worker)]
    [other] = workers - {mine}
    return job_id, mine, other


def assert_completed_by(api: Client, job_id: str, worker: str) -> dict[str, Any]:
    """The first attempt was lost, and the second one completed on this worker."""
    job = wait_for(api, job_id, "completed", "failed")
    assert job["status"] == "completed", job
    assert job["result"] == {"slept": 10, "ran_on": worker, "attempt": 2}
    assert job["failure_count"] == 1
    attempts = api.get(f"/jobs/{job_id}/attempts").json()["items"]
    assert [(attempt["outcome"], attempt["error_type"]) for attempt in attempts] == [
        ("failed", "lease_expired"),
        ("completed", None),
    ]
    return job


def test_another_worker_completes_the_job_of_one_that_was_killed(api: Client) -> None:
    job_id, killed, other = start_job_on_one_of(api, start_workers(2))
    docker("kill", killed)
    assert_completed_by(api, job_id, other)


def test_a_worker_that_was_paused_cannot_change_a_job_that_ran_elsewhere(api: Client) -> None:
    job_id, paused, other = start_job_on_one_of(api, start_workers(2))
    docker("pause", paused)
    try:
        before = assert_completed_by(api, job_id, other)
    finally:
        docker("unpause", paused)
    # Its handler may have ended or not by the time it finds out that its lease is over.
    noticed = ("the handler was stopped", "The outcome was not recorded")
    eventually(lambda: any(message in log_of(paused) for message in noticed))
    assert assert_completed_by(api, job_id, other) == before


def test_jobs_queued_when_redis_restarts_all_complete(api: Client) -> None:
    start_workers(1)
    scheduler = compose("ps", "--quiet", "scheduler")
    message = "Put missing job IDs back in Redis"
    repairs = log_of(scheduler).count(message)
    # One for each of the worker's 4 slots, so that the jobs after them stay in Redis.
    busy = [submit(api, "sleep", {"seconds": 15}) for _ in range(4)]
    for job_id in busy:
        wait_for(api, job_id, "running")
    waiting = [submit(api, "hello", {"name": "Ada"}) for _ in range(20)]
    for job_id in waiting:
        wait_for(api, job_id, "queued")
    compose("restart", "redis")
    assert {api.get(f"/jobs/{job_id}").json()["status"] for job_id in waiting} == {"queued"}

    for job_id in busy + waiting:
        assert wait_for(api, job_id, "completed", "failed")["status"] == "completed"
        attempts = api.get(f"/jobs/{job_id}/attempts").json()["items"]
        assert [attempt["attempt"] for attempt in attempts] == [1]
    assert log_of(scheduler).count(message) > repairs  # or Redis had kept them


def test_compose_restarts_a_scheduler_that_exits(api: Client) -> None:
    start_workers(1)
    scheduler = compose("ps", "--quiet", "scheduler")

    def state(field: str) -> str:
        return docker("inspect", "--format", f"{{{{.{field}}}}}", scheduler)

    restarts, started = int(state("RestartCount")), state("State.StartedAt")
    # From the inside: Docker does not restart a container that someone stops with "docker kill".
    # Process 1 is the init process, and the scheduler is its only child.
    kill = "kill -9 $(cat /proc/1/task/1/children)"
    compose("exec", "--detach", "scheduler", "sh", "-c", kill)
    eventually(lambda: int(state("RestartCount")) == restarts + 1)
    eventually(lambda: state("State.Running") == "true" and state("State.StartedAt") != started)
    # Only a scheduler makes a failed job run again.
    job = wait_for(api, submit(api, "flaky", None), "completed", "failed")
    assert job["status"] == "completed", job
