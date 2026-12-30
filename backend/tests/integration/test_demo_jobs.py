"""The script that sends sample jobs to the demo, against a real server."""

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from itertools import cycle
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

EXAMPLES = Path(__file__).parents[2] / "examples"

type RunApi = Callable[..., AbstractContextManager[tuple[str, Path]]]


@pytest.fixture
def demo_jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.syspath_prepend(str(EXAMPLES))
    yield __import__("demo_jobs")


@pytest.fixture
def key(new_app: Callable[[], dict[str, str]]) -> str:
    return new_app()["Authorization"].removeprefix("Bearer ")


def jobs_of(engine: Engine, key: str) -> list[tuple[str, str]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT task, status FROM jobs WHERE application_id ="
                " (SELECT application_id FROM api_keys WHERE prefix = :prefix) ORDER BY id"
            ),
            {"prefix": key.removeprefix("tf_")[:12]},
        )
        return [(row.task, row.status) for row in rows]


def test_the_api_takes_every_job_and_the_example_worker_knows_every_task(
    demo_jobs: Any, key: str, run_api: RunApi, engine: Engine
) -> None:
    import example_tasks

    with run_api() as (base, _):
        client = demo_jobs.Client(base, key)
        client.prepare()
        client.prepare()  # after a restart, everything exists already
        jobs = cycle(demo_jobs.JOBS)
        for _ in demo_jobs.JOBS:
            client.step(jobs)
    found = jobs_of(engine, key)
    assert [task for task, _ in found] == [job["task"] for job in demo_jobs.JOBS]
    assert {"hello", "sleep", "flaky", "fail"} == {task for task, _ in found}
    assert all(hasattr(example_tasks, task) for task, _ in found)
    assert [status for _, status in found].count("scheduled") == 1


def test_it_stops_while_no_worker_keeps_up(
    demo_jobs: Any, key: str, run_api: RunApi, engine: Engine
) -> None:
    with run_api() as (base, _):
        client = demo_jobs.Client(base, key)
        client.prepare()
        jobs = cycle([demo_jobs.JOBS[0]])
        for _ in range(demo_jobs.MOST_WAITING + 10):
            client.step(jobs)
        assert len(jobs_of(engine, key)) == demo_jobs.MOST_WAITING
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE jobs SET status = 'completed', finished_at = now()"
                    " WHERE status IN ('pending', 'queued')"
                )
            )
        client.step(jobs)
        assert len(jobs_of(engine, key)) == demo_jobs.MOST_WAITING + 1


def test_it_carries_on_after_the_api_was_away(
    key: str, run_api: RunApi, engine: Engine, tmp_path: Path
) -> None:
    with run_api() as (base, _):
        port = base.rsplit(":", 1)[1]
    # The API is stopped now, and the script starts first.
    log = tmp_path / "demo.log"
    code = (
        "import demo_jobs as d; d.SECONDS_AFTER_AN_ERROR = d.SECONDS_BETWEEN_JOBS = 0.1; d.main()"
    )
    env = {**os.environ, "TASKFLOW_DEMO_KEY": key, "TASKFLOW_DEMO_URL": base}
    with log.open("wb") as stream:
        script = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", code], cwd=EXAMPLES, env=env, stdout=stream, stderr=stream
        )
        try:
            time.sleep(1)
            for _ in range(2):  # it also survives a restart in the middle
                before = len(jobs_of(engine, key))
                with run_api(TASKFLOW_API_PORT=port):
                    deadline = time.monotonic() + 20
                    while len(jobs_of(engine, key)) < before + 3:
                        assert time.monotonic() < deadline, log.read_text()
                        time.sleep(0.1)
            assert script.poll() is None
        finally:
            script.terminate()
            script.wait(10)
    output = log.read_text()
    assert "Trying again" in output
    assert key not in output


def test_without_a_key_it_says_so(tmp_path: Path) -> None:
    env = {name: value for name, value in os.environ.items() if name != "TASKFLOW_DEMO_KEY"}
    done = subprocess.run(  # noqa: S603
        [sys.executable, EXAMPLES / "demo_jobs.py"], env=env, capture_output=True, text=True
    )
    assert done.returncode == 1
    assert "TASKFLOW_DEMO_KEY" in done.stderr
