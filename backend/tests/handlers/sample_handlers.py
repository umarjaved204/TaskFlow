"""Handlers that the tests run in real child processes."""

import os
import sys
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from taskflow.worker.tasks import task


@task("echo")
def echo(payload: Any, job_id: UUID, attempt: int) -> object:
    return {"payload": payload, "job_id": str(job_id), "attempt": attempt, "pid": os.getpid()}


@task("sleep")
def sleep(payload: float, job_id: UUID, attempt: int) -> str:
    time.sleep(payload)
    return "slept"


@task("busy")
def busy(payload: str | None, job_id: UUID, attempt: int) -> None:
    """Never ends. If given a file, keeps making it longer."""
    while True:
        if payload is not None:
            with Path(payload).open("a") as file:
                file.write(".")


@task("die")
def die(payload: Any, job_id: UUID, attempt: int) -> None:
    os._exit(3)


@task("fail")
def fail(payload: Any, job_id: UUID, attempt: int) -> None:
    raise ValueError("no such address")


@task("exit")
def exit_(payload: Any, job_id: UUID, attempt: int) -> None:
    sys.exit("done here")


@task("return_a_set")
def return_a_set(payload: Any, job_id: UUID, attempt: int) -> object:
    return {1, 2}
