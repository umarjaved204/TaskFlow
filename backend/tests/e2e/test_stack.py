"""Tests of the running Compose stack, over HTTP.

They start, stop, kill and pause its workers, stop and restart Redis, and restart the scheduler and
run a second one.
"""

import hashlib
import json
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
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
    return scale("worker", count)


def scale(service: str, count: int) -> set[str]:
    """Leave this many running, and return their host names, which are short container IDs."""
    compose(
        *("up", "--detach", "--wait", "--no-deps", "--no-recreate"),
        *("--scale", f"{service}={count}", service),
    )
    hosts = {container[:12] for container in compose("ps", "--quiet", service).split()}
    assert len(hosts) == count
    return hosts


@contextmanager
def new_application() -> Iterator[Client]:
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


@pytest.fixture(scope="module")
def api() -> Iterator[Client]:
    with new_application() as client:
        yield client
    start_workers(1)


@pytest.fixture
def busy_api(api: Client) -> Iterator[Client]:
    """For a test with hundreds of requests, which would use up the rate limit of the others."""
    with new_application() as client:
        yield client


def test_our_containers_have_few_rights_and_never_the_superusers_password() -> None:
    """Runs first, so that all of them are still there."""

    def variables(service: str) -> dict[str, str]:
        container = compose("ps", "--all", "--quiet", service).splitlines()[0]
        lines = json.loads(docker("inspect", "--format", "{{json .Config.Env}}", container))
        return dict(line.split("=", 1) for line in lines if "=" in line)

    superuser = variables("postgres")["POSTGRES_PASSWORD"]
    assert superuser
    users = {}
    for service in ("migrate", "api", "scheduler", "worker"):
        container = compose("ps", "--all", "--quiet", service).splitlines()[0]
        environment = variables(service)
        assert superuser not in str(environment), service
        users[service] = str(urlsplit(environment["TASKFLOW_DATABASE_URL"]).username)
        host = json.loads(docker("inspect", "--format", "{{json .HostConfig}}", container))
        assert host["CapDrop"] == ["ALL"]
        assert host["SecurityOpt"] == ["no-new-privileges:true"]
        assert host["PidsLimit"] == 512
    assert users == {
        **{"migrate": "taskflow_owner", "worker": "taskflow_worker"},
        **{"api": "taskflow_app", "scheduler": "taskflow_app"},
    }


def test_postgres_does_not_log_the_rows_it_refuses() -> None:
    # The value is worked out by Postgres, so that it is not in the logged statement.
    secret = hashlib.md5(b"payload", usedforsecurity=False).hexdigest()
    sql = "CREATE TEMP TABLE t (x text CHECK (x = '')); INSERT INTO t SELECT md5('payload')"
    psql = ("exec", "-T", "postgres", "psql", "--username", "taskflow", "--command", sql)
    with pytest.raises(AssertionError, match=secret):  # psql itself does see it
        compose(*psql)
    log = log_of(compose("ps", "--quiet", "postgres"))
    assert 'new row for relation "t" violates check constraint' in log
    assert secret not in log


def create_queue(api: Client, name: str, **settings: object) -> None:
    response = api.post("/queues", json={"name": name, **settings})
    assert response.status_code == 201, response.text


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


def test_three_workers_run_300_jobs_once_each(busy_api: Client) -> None:
    workers = start_workers(3)
    # Long enough that no worker can finish them all before the others join in.
    ids = [submit(busy_api, "sleep", {"seconds": 0.2}) for _ in range(300)]
    jobs = [wait_for(busy_api, job_id, "completed", "failed") for job_id in ids]
    assert {job["status"] for job in jobs} == {"completed"}
    assert {job["result"]["ran_on"] for job in jobs} == workers
    for job_id in ids:
        attempts = busy_api.get(f"/jobs/{job_id}/attempts").json()["items"]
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


@pytest.fixture(scope="module")
def every_minute(api: Client) -> Iterator[datetime]:
    """Two schedulers and a schedule that runs every minute. Returns its first run time.

    It runs in the background of the tests below, and the last one looks at the result.
    """
    schedulers = scale("scheduler", 2)
    create_queue(api, "minutes")
    body = {
        **{"name": "every-minute", "cron": "* * * * *", "queue": "minutes"},
        **{"task": "hello", "payload": {"name": "Ada"}, "overlap": "allow"},
    }
    created = api.post("/schedules", json=body)
    assert created.status_code == 201, created.text
    try:
        yield datetime.fromisoformat(created.json()["next_run_at"])
        assert {c[:12] for c in compose("ps", "--quiet", "scheduler").split()} == schedulers
    finally:
        api.delete("/schedules/every-minute")  # or it would go on for ever
        scale("scheduler", 1)


def test_three_workers_respect_a_limit_of_five(busy_api: Client, every_minute: datetime) -> None:
    workers = start_workers(3)

    def all_run_jobs() -> bool:
        ids = [submit(busy_api, "sleep", {"seconds": 1}) for _ in range(12)]
        return {
            wait_for(busy_api, job_id, "completed")["result"]["ran_on"] for job_id in ids
        } == workers

    eventually(all_run_jobs)  # a new worker can need many seconds to get its slots ready
    # A worker has 4 slots, so it takes at least two of them to reach the limit.
    create_queue(busy_api, "five", concurrency_limit=5)
    ids = [submit(busy_api, "sleep", {"seconds": 1}, queue="five") for _ in range(20)]
    jobs = [wait_for(busy_api, job_id, "completed", "failed") for job_id in ids]
    assert {job["status"] for job in jobs} == {"completed"}
    events = []
    for job_id in ids:
        [attempt] = busy_api.get(f"/jobs/{job_id}/attempts").json()["items"]
        events += [(attempt["started_at"], 1), (attempt["finished_at"], -1)]
    running = most = 0
    for _, change in sorted(events, key=lambda event: datetime.fromisoformat(event[0])):
        running += change
        most = max(most, running)
    assert most == 5


def test_a_queue_is_paused_with_jobs_waiting_and_resumed(busy_api: Client) -> None:
    start_workers(1)
    create_queue(busy_api, "pausing")
    ids = [submit(busy_api, "sleep", {"seconds": 1}, queue="pausing") for _ in range(24)]

    def statuses() -> list[str]:
        return [busy_api.get(f"/jobs/{job_id}").json()["status"] for job_id in ids]

    eventually(lambda: "running" in statuses())
    assert busy_api.post("/queues/pausing/pause").status_code == 200
    eventually(lambda: "running" not in statuses())  # those that ran may finish
    done = statuses().count("completed")
    assert 0 < done < 24
    time.sleep(3)
    assert statuses().count("completed") == done
    assert "running" not in statuses()
    assert busy_api.post("/queues/pausing/resume").status_code == 200
    for job_id in ids:
        assert wait_for(busy_api, job_id, "completed", "failed")["status"] == "completed"
        attempts = busy_api.get(f"/jobs/{job_id}/attempts").json()["items"]
        assert [attempt["attempt"] for attempt in attempts] == [1]


def test_a_small_queue_finishes_while_a_large_one_is_busy(busy_api: Client) -> None:
    start_workers(1)
    create_queue(busy_api, "large")
    create_queue(busy_api, "small")
    large = [submit(busy_api, "sleep", {"seconds": 0.2}, queue="large") for _ in range(300)]
    small = [submit(busy_api, "sleep", {"seconds": 0.2}, queue="small") for _ in range(10)]
    for job_id in small:
        assert wait_for(busy_api, job_id, "completed", "failed")["status"] == "completed"
    # The best score comes first, so this is the last of the large queue's jobs to start.
    assert busy_api.get(f"/jobs/{large[-1]}").json()["status"] in ("pending", "queued")
    for job_id in large:
        wait_for(busy_api, job_id, "completed")


def test_a_delayed_job_does_not_start_early(api: Client) -> None:
    start_workers(1)
    # From a time the database gave, so that this machine's clock does not matter.
    now = datetime.fromisoformat(
        api.get(f"/jobs/{submit(api, 'hello', {'name': 'Ada'})}").json()["created_at"]
    )
    run_at = now + timedelta(seconds=6)
    job_id = submit(api, "hello", {"name": "Ada"}, run_at=run_at.isoformat())
    assert api.get(f"/jobs/{job_id}").json()["status"] == "scheduled"
    assert wait_for(api, job_id, "completed", "failed")["status"] == "completed"
    [attempt] = api.get(f"/jobs/{job_id}/attempts").json()["items"]
    waited = datetime.fromisoformat(attempt["started_at"]) - run_at
    assert timedelta(0) <= waited < timedelta(seconds=10)


def test_new_jobs_use_the_changed_settings_of_a_queue(api: Client) -> None:
    start_workers(1)
    create_queue(api, "changing")
    changed = api.patch("/queues/changing", json={"default_timeout_seconds": 1, "max_retries": 0})
    assert changed.status_code == 200, changed.text
    job = wait_for(api, submit(api, "sleep", {"seconds": 60}, queue="changing"), "failed")
    assert (job["error_type"], job["timeout_seconds"], job["failure_count"]) == ("timeout", 1, 1)


def test_a_limited_job_that_ends_while_redis_is_down_loses_nothing(api: Client) -> None:
    start_workers(1)
    create_queue(api, "single", concurrency_limit=1)
    first = submit(api, "sleep", {"seconds": 8}, queue="single")
    second = submit(api, "hello", {"name": "Ada"}, queue="single")
    wait_for(api, first, "running")
    compose("stop", "redis")
    try:
        assert api.get(f"/jobs/{first}").json()["status"] == "running"  # so it ends without Redis
        assert wait_for(api, first, "completed", "failed")["status"] == "completed"
        time.sleep(2)
        assert api.get(f"/jobs/{second}").json()["status"] == "pending"
    finally:
        compose("start", "redis")
    assert wait_for(api, second, "completed", "failed")["status"] == "completed"
    for job_id in (first, second):
        attempts = api.get(f"/jobs/{job_id}/attempts").json()["items"]
        assert [attempt["attempt"] for attempt in attempts] == [1]


def test_two_schedulers_create_one_job_for_each_minute(api: Client, every_minute: datetime) -> None:
    def runs() -> list[dict[str, Any]]:
        """Oldest first."""
        items: list[dict[str, Any]] = api.get("/jobs", params={"queue": "minutes"}).json()["items"]
        return items[::-1]

    eventually(lambda: len(runs()) >= 3, seconds=200)  # the first and two minutes more
    found = runs()
    assert [datetime.fromisoformat(job["scheduled_for"]) for job in found] == [
        every_minute + timedelta(minutes=number) for number in range(len(found))
    ]
    for job in found:
        assert job["schedule"] == "every-minute"
        assert wait_for(api, job["id"], "completed", "failed")["status"] == "completed"
