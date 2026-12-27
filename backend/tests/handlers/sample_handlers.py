"""Handlers that the tests run in real child processes."""

import logging
import multiprocessing
import os
import sys
import time
from pathlib import Path
from threading import Thread
from typing import Any
from uuid import UUID

from taskflow.worker.tasks import NonRetryableError, task

logger = logging.getLogger(__name__)


@task("echo")
def echo(payload: Any, job_id: UUID, attempt: int) -> object:
    return {"payload": payload, "job_id": str(job_id), "attempt": attempt, "pid": os.getpid()}


@task("sleep")
def sleep(payload: float, job_id: UUID, attempt: int) -> str:
    time.sleep(payload)
    return "slept"


@task("span")
def span(payload: float, job_id: UUID, attempt: int) -> list[float]:
    """Returns when it started and ended. All processes on a machine share this clock."""
    started = time.monotonic()
    time.sleep(payload)
    return [started, time.monotonic()]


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


@task("hang_once")
def hang_once(payload: Any, job_id: UUID, attempt: int) -> int:
    if attempt == 1:
        time.sleep(600)
    return attempt


@task("kill_worker")
def kill_worker(payload: Any, job_id: UUID, attempt: int) -> None:
    worker = multiprocessing.parent_process()
    assert worker is not None
    assert worker.pid is not None
    os.kill(worker.pid, 9)  # SIGKILL, a name that Windows does not have
    time.sleep(600)


@task("fail")
def fail(payload: str | None, job_id: UUID, attempt: int) -> None:
    raise ValueError(payload or "no such address")


class NoSuchAccountError(NonRetryableError):
    pass


@task("refuse")
def refuse(payload: Any, job_id: UUID, attempt: int) -> None:
    raise NonRetryableError("never again")


@task("refuse_by_subclass")
def refuse_by_subclass(payload: Any, job_id: UUID, attempt: int) -> None:
    raise NoSuchAccountError("account 7")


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


@task("return_nan")
def return_nan(payload: Any, job_id: UUID, attempt: int) -> object:
    return [float("nan")]


@task("return_nul")
def return_nul(payload: Any, job_id: UUID, attempt: int) -> object:
    return {"text": "nul \0"}


@task("return_itself")
def return_itself(payload: Any, job_id: UUID, attempt: int) -> object:
    """A list inside itself has no end."""
    result: list[object] = []
    result.append(result)
    return result


@task("return_text")
def return_text(payload: int, job_id: UUID, attempt: int) -> object:
    return "x" * payload


@task("return_too_much")
def return_too_much(payload: Any, job_id: UUID, attempt: int) -> object:
    return "x" * 5_000_000


@task("return_a_tuple")
def return_a_tuple(payload: Any, job_id: UUID, attempt: int) -> object:
    return (1, 2)
