"""Handlers that the tests run in real child processes."""

import logging
import os
import sys
import time
from pathlib import Path
from threading import Thread
from typing import Any
from uuid import UUID

from taskflow.worker.tasks import task

logger = logging.getLogger(__name__)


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
def fail(payload: str | None, job_id: UUID, attempt: int) -> None:
    raise ValueError(payload or "no such address")


@task("fail_oddly")
def fail_oddly(payload: Any, job_id: UUID, attempt: int) -> None:
    """Postgres can store neither character in this message."""
    raise ValueError("nul \0 and half a pair \ud800")


@task("fail_hugely")
def fail_hugely(payload: Any, job_id: UUID, attempt: int) -> None:
    raise ValueError("x" * 5_000_000)


@task("log")
def log(payload: Any, job_id: UUID, attempt: int) -> None:
    logger.info("from the handler")
    thread = Thread(target=logger.info, args=("from a thread",))
    thread.start()
    thread.join()


@task("exit")
def exit_(payload: Any, job_id: UUID, attempt: int) -> None:
    sys.exit("done here")


@task("return_a_set")
def return_a_set(payload: Any, job_id: UUID, attempt: int) -> object:
    return {1, 2}
