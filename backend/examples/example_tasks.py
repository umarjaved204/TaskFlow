"""Example handlers. The worker in docker-compose.yml runs these."""

import socket
import time
from typing import Any
from uuid import UUID

from taskflow.worker.tasks import task


@task("hello")
def hello(payload: dict[str, str], job_id: UUID, attempt: int) -> dict[str, Any]:
    return {"greeting": f"Hello, {payload['name']}!", "ran_on": socket.gethostname()}


@task("sleep")
def sleep(payload: dict[str, float], job_id: UUID, attempt: int) -> dict[str, Any]:
    time.sleep(payload["seconds"])
    return {"slept": payload["seconds"], "ran_on": socket.gethostname(), "attempt": attempt}


@task("fail")
def fail(payload: Any, job_id: UUID, attempt: int) -> None:
    raise ValueError("This example always fails.")


@task("flaky")
def flaky(payload: Any, job_id: UUID, attempt: int) -> str:
    if attempt < 3:
        raise ConnectionError(f"Attempt {attempt} always fails.")
    return f"It worked on attempt {attempt}."
