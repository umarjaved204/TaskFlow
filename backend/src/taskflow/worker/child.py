import json
import logging
import multiprocessing
import os
import signal
import sys
import time
from collections.abc import Callable, Sequence
from importlib import import_module
from multiprocessing.connection import Connection, wait
from multiprocessing.context import SpawnProcess
from threading import Event, Thread, Timer
from typing import Any
from uuid import UUID

from taskflow.domain.json_values import (
    InvalidJsonError,
    JsonTooLargeError,
    check_json,
    check_size,
)
from taskflow.engine.claim import Claim
from taskflow.engine.finish import Outcome
from taskflow.observability.logs import configure_logging
from taskflow.worker.tasks import NonRetryableError, handlers

logger = logging.getLogger(__name__)

# The parent has threads and open connections, which a forked child would share.
_spawn = multiprocessing.get_context("spawn")

READY_SECONDS = 2.0
START_SECONDS = 10.0
CHECK_SECONDS = 0.5
PAUSE_SECONDS = 1.0

_READY = "ready"
_STARTED = "started"


class _LeaseOverError(Exception):
    pass


class Child:
    """A process that runs one handler at a time. It is reused until it has to be killed."""

    def __init__(self, modules: Sequence[str], worker_id: UUID) -> None:
        """The modules are imported in the process, to register their handlers."""
        self._modules = modules
        self._worker_id = worker_id
        self._process: SpawnProcess | None = None
        self._pipe: Any  # a Connection, but Windows has a class of its own
        self._ready = False

    def wait_until_ready(self) -> bool:
        """Start the process if there is none, and wait briefly for it to import its modules."""
        if self._process is not None and not self._process.is_alive():
            self.kill()
        if self._process is None:
            self._start()
        if not self._ready:
            try:
                if self._pipe.poll(READY_SECONDS):
                    self._ready = self._pipe.recv() == _READY
            except (EOFError, OSError):
                logger.error("The handler process ended before it was ready")
                self.kill()
                time.sleep(PAUSE_SECONDS)
        return self._ready

    def run(
        self, claim: Claim, lease_is_over: Callable[[], bool] = lambda: False
    ) -> Outcome | None:
        """Run the job. Only call this once wait_until_ready() has returned True.

        If the lease ends first, the process is killed at once and there is no outcome.
        """
        job = (claim.task, claim.payload, claim.job_id, claim.attempt)
        try:
            self._guard(lambda: self._pipe.send(job))
            if not self._wait(START_SECONDS, lease_is_over):
                return self._give_up(
                    "start_timeout", f"The handler did not start within {START_SECONDS:g} s."
                )
            message = self._guard(self._pipe.recv)
            if message == _STARTED:
                if not self._wait(claim.timeout_seconds, lease_is_over):
                    return self._give_up(
                        "timeout", f"The handler ran for more than {claim.timeout_seconds} s."
                    )
                message = self._guard(self._pipe.recv)
        except _LeaseOverError:
            self.kill()
            return None
        except (EOFError, OSError):
            return self._give_up("process_died", "The process running the handler ended.")
        assert isinstance(message, Outcome)  # noqa: S101
        return message

    def kill(self) -> None:
        """End the process, whatever it is doing. The next wait_until_ready() starts a new one."""
        if self._process is not None:
            self._process.kill()
            self._process.join()
            self._process.close()
            self._pipe.close()
        self._process = None
        self._ready = False

    def _start(self) -> None:
        self._pipe, theirs = _spawn.Pipe()
        # Daemon, so that a normal exit of the worker ends it too.
        self._process = _spawn.Process(
            target=_main, args=(theirs, self._modules, self._worker_id), daemon=True
        )
        self._process.start()
        theirs.close()  # or the pipe would stay open after the child has died

    def _wait(self, seconds: float, lease_is_over: Callable[[], bool]) -> bool:
        """Wait for a message. The slot's own thread checks the lease, so nothing can delay that."""
        deadline = time.monotonic() + seconds
        while not lease_is_over():
            left = deadline - time.monotonic()
            if self._pipe.poll(max(0, min(CHECK_SECONDS, left))):
                return True
            if left <= 0:
                return False
        raise _LeaseOverError

    def _give_up(self, error_type: str, message: str) -> Outcome:
        self.kill()
        return Outcome(error_type=error_type, error_message=message)

    def _guard[T](self, transfer: Callable[[], T]) -> T:
        """Sending or receiving blocks if the process freezes halfway. Killing it ends that."""
        assert self._process is not None  # noqa: S101
        process, expired = self._process, Event()

        def expire() -> None:
            expired.set()
            process.kill()

        timer = Timer(START_SECONDS, expire)
        timer.start()
        try:
            return transfer()
        finally:
            timer.cancel()
            timer.join()
            if expired.is_set():
                raise EOFError


def _main(pipe: Connection, modules: Sequence[str], worker_id: UUID) -> None:
    # Not log_context: threads that a handler starts would log without it.
    fields: dict[str, object] = {"worker_id": worker_id}
    configure_logging(fields)
    # Ctrl+C reaches every process in the terminal, but the worker lets running jobs finish.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    Thread(target=_exit_with_parent, daemon=True).start()
    try:
        for module in modules:
            import_module(module)
    except Exception:
        logger.exception("Could not import the handlers")
        sys.exit(1)
    pipe.send(_READY)
    while True:
        try:
            task, payload, job_id, attempt = pipe.recv()
        except EOFError:
            return
        handler = handlers.get(task)
        if handler is None:
            pipe.send(
                Outcome(error_type="unknown_task", error_message=f"No handler for task {task!r}.")
            )
            continue
        fields.update(job_id=job_id, attempt=attempt)
        pipe.send(_STARTED)
        try:
            result = handler(payload, job_id, attempt)
        except (Exception, SystemExit) as error:
            logger.exception("The handler failed")  # the only place its traceback goes
            outcome = Outcome(
                error_type=type(error).__name__,
                error_message=str(error),
                retryable=not isinstance(error, NonRetryableError),
            )
        else:
            outcome = _check_result(result)
        del fields["job_id"], fields["attempt"]
        pipe.send(outcome)


def _check_result(result: object) -> Outcome:
    """Only a result that Postgres can store may complete the job.

    Others are not retried: the handler has already run, and would most likely return the same.
    """
    try:
        # Only plain JSON values go back: the parent has not imported the handlers' classes.
        result = json.loads(json.dumps(result))
        check_json(result)
        check_size(result)
    except JsonTooLargeError as error:
        return Outcome(
            error_type="result_too_large",
            error_message=f"The result is too large: {error}.",
            retryable=False,
        )
    except InvalidJsonError as error:
        return Outcome(
            error_type="invalid_result",
            error_message=f"The result cannot be stored: {error}.",
            retryable=False,
        )
    except Exception as error:  # json.dumps runs the result's own code, which can raise anything
        return Outcome(
            error_type="invalid_result",
            error_message=f"The result is not JSON: {error}",
            retryable=False,
        )
    return Outcome(result=result)


def _exit_with_parent() -> None:
    """If the worker is killed, stop at once, even in the middle of a handler."""
    parent = multiprocessing.parent_process()
    assert parent is not None  # noqa: S101
    wait([parent.sentinel])
    os._exit(1)
