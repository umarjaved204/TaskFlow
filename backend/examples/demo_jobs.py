"""Keeps sending sample jobs to a TaskFlow that shows a demo, as any client would: with an API key.

It needs only Python, and the example_tasks on the workers:

    TASKFLOW_DEMO_KEY=tf_... python examples/demo_jobs.py
"""

import json
import os
import sys
import time
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import cycle
from typing import Any
from urllib.error import HTTPError

URL = os.environ.get("TASKFLOW_DEMO_URL", "http://127.0.0.1:8000")
SECONDS_BETWEEN_JOBS = 2.0
SECONDS_AFTER_AN_ERROR = 10.0
# If this many are waiting, no worker keeps up, so more jobs would only pile up.
MOST_WAITING = 20

QUEUES = ("emails", "reports")
SCHEDULE = {
    **{"name": "hourly-report", "cron": "0 * * * *"},
    **{"queue": "reports", "task": "sleep", "payload": {"seconds": 20}},
}


def _hello(name: str, **values: Any) -> dict[str, Any]:
    return {"queue": "emails", "task": "hello", "payload": {"name": name}, **values}


def _sleep(seconds: float, **values: Any) -> dict[str, Any]:
    return {"queue": "reports", "task": "sleep", "payload": {"seconds": seconds}, **values}


# In turn and not at random, so that every kind of job comes within half a minute.
JOBS: tuple[dict[str, Any], ...] = (
    _hello("Ada"),
    _sleep(4),
    _hello("Grace"),
    {"queue": "emails", "task": "flaky"},  # succeeds at the third attempt
    _sleep(9),
    _hello("Alan", priority=5),
    _sleep(2),
    {"queue": "reports", "task": "fail", "max_retries": 1},  # fails for good
    _hello("Edsger"),
    _sleep(15),
    _hello("Barbara", delay=30),
    _sleep(6),
)


class Client:
    def __init__(self, url: str, key: str) -> None:
        self._url = f"{url}/api/v1"
        self._headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def send(self, path: str, body: dict[str, Any] | None = None) -> Any:
        """GET, or POST if there is a body."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self._url + path, data, self._headers)  # noqa: S310
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return json.load(response)

    def create(self, path: str, body: dict[str, Any]) -> None:
        """Do nothing if it already exists, from an earlier start."""
        try:
            self.send(path, body)
        except HTTPError as error:
            if error.code != 409:
                raise

    def prepare(self) -> None:
        for name in QUEUES:
            self.create("/queues", {"name": name})
        self.create("/schedules", SCHEDULE)

    def waiting(self) -> int:
        """The jobs that could start now, counted up to MOST_WAITING of each state."""
        lists = (
            self.send(f"/jobs?status={status}&limit={MOST_WAITING}")
            for status in ("pending", "queued")
        )
        return sum(len(found["items"]) for found in lists)

    def submit(self, job: dict[str, Any]) -> None:
        body = dict(job)
        if delay := body.pop("delay", None):
            body["run_at"] = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
        self.send("/jobs", body)

    def step(self, jobs: Iterator[dict[str, Any]]) -> None:
        if self.waiting() < MOST_WAITING:
            self.submit(next(jobs))


def main() -> None:
    key = os.environ.get("TASKFLOW_DEMO_KEY")
    if not key:
        sys.exit("Set TASKFLOW_DEMO_KEY to an API key.")
    client, jobs, prepared = Client(URL, key), cycle(JOBS), False
    while True:
        try:
            if not prepared:
                client.prepare()
                prepared = True
                print("Sending sample jobs", flush=True)
            client.step(jobs)
        except (
            OSError,
            ValueError,
        ) as error:  # the API is down, or refuses: HTTPError is an OSError
            print(f"Trying again in {SECONDS_AFTER_AN_ERROR:g} s: {error}", flush=True)
            time.sleep(SECONDS_AFTER_AN_ERROR)
        else:
            time.sleep(SECONDS_BETWEEN_JOBS)


if __name__ == "__main__":
    main()
