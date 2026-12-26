import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from taskflow.domain.json_values import MAX_BYTES
from taskflow.engine.claim import Claim
from taskflow.engine.finish import Outcome
from taskflow.worker import child as child_module
from taskflow.worker.child import Child

HANDLERS = Path(__file__).parents[1] / "handlers"


def job(task: str, payload: Any = None, timeout: int = 20) -> Claim:
    return Claim(uuid4(), 1, task, payload, timeout)


def get_ready(child: Child) -> None:
    deadline = time.monotonic() + 30
    while not child.wait_until_ready():
        assert time.monotonic() < deadline


def pid(child: Child) -> int:
    """Run a job, which also proves that the child works."""
    get_ready(child)
    outcome = child.run(job("echo"))
    assert outcome is not None
    assert outcome.error_type is None
    return int(outcome.result["pid"])


@pytest.fixture
def child(monkeypatch: pytest.MonkeyPatch) -> Iterator[Child]:
    monkeypatch.syspath_prepend(HANDLERS)
    child = Child(["sample_handlers"], uuid4())
    get_ready(child)
    yield child
    child.kill()


def test_a_handler_gets_its_job_and_the_child_is_reused(child: Child) -> None:
    claim = Claim(uuid4(), 7, "echo", {"text": "é" * 100_000}, 20)  # more than a pipe can buffer
    outcome = child.run(claim)
    assert outcome is not None
    assert outcome == Outcome(
        {
            "payload": claim.payload,
            "job_id": str(claim.job_id),
            "attempt": 7,
            "pid": outcome.result["pid"],
        }
    )
    assert outcome.result["pid"] != os.getpid()
    assert pid(child) == outcome.result["pid"]


@pytest.mark.parametrize(
    ("task", "error_type", "error_message"),
    [
        ("nope", "unknown_task", "No handler for task 'nope'."),
        ("fail", "ValueError", "no such address"),
        ("exit", "SystemExit", "done here"),
        ("refuse", "NonRetryableError", "never again"),
        ("refuse_by_subclass", "NoSuchAccountError", "account 7"),
        (
            "return_a_set",
            "invalid_result",
            "The result is not JSON: Object of type set is not JSON serializable",
        ),
        (
            "return_nan",
            "invalid_result",
            "The result cannot be stored: NaN and infinite numbers are not JSON.",
        ),
        (
            "return_nul",
            "invalid_result",
            "The result cannot be stored: text must not contain NUL characters.",
        ),
        (
            "return_itself",
            "invalid_result",
            "The result is not JSON: Circular reference detected",
        ),
        (
            "return_too_much",
            "result_too_large",
            "The result is too large: 5000002 bytes of JSON; the limit is 262144.",
        ),
    ],
)
def test_an_error_is_reported_and_the_child_stays_usable(
    child: Child, task: str, error_type: str, error_message: str
) -> None:
    before = pid(child)
    retryable = error_type in ("unknown_task", "ValueError", "SystemExit")
    assert child.run(job(task)) == Outcome(None, error_type, error_message, retryable)
    assert pid(child) == before


def test_results_up_to_the_limit_are_kept(child: Child) -> None:
    longest = MAX_BYTES - 2  # the quotes make up the difference
    assert child.run(job("return_text", longest)) == Outcome("x" * longest)
    over = child.run(job("return_text", longest + 1))
    assert over is not None
    assert over.error_type == "result_too_large"


def test_a_tuple_becomes_a_list(child: Child) -> None:
    assert child.run(job("return_a_tuple")) == Outcome([1, 2])


def test_a_handler_stuck_in_a_busy_loop_is_killed_on_time(child: Child) -> None:
    before = pid(child)
    started = time.monotonic()
    outcome = child.run(job("busy", timeout=1))
    assert outcome == Outcome(None, "timeout", "The handler ran for more than 1 s.")
    assert 1 <= time.monotonic() - started < 2
    assert pid(child) != before


def test_a_child_that_dies_is_reported_and_replaced(child: Child) -> None:
    before = pid(child)
    started = time.monotonic()
    outcome = child.run(job("die"))
    assert outcome is not None
    assert outcome.error_type == "process_died"
    assert time.monotonic() - started < 5  # it did not wait for the timeout
    assert pid(child) != before


class SlowToArrive:
    """Unpickling this, which the child does before it starts the handler, takes a while."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def __reduce__(self) -> tuple[Any, ...]:
        return (time.sleep, (self.seconds,))


def test_the_timeout_counts_from_when_the_handler_starts(child: Child) -> None:
    started = time.monotonic()
    outcome = child.run(job("echo", SlowToArrive(2), timeout=1))
    assert outcome is not None
    assert outcome.error_type is None
    assert time.monotonic() - started >= 2


def test_a_handler_that_does_not_start_in_time_is_replaced(
    child: Child, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = pid(child)
    monkeypatch.setattr(child_module, "START_SECONDS", 0.5)
    outcome = child.run(job("echo", SlowToArrive(20)))
    assert outcome is not None
    assert outcome.error_type == "start_timeout"
    monkeypatch.undo()
    monkeypatch.syspath_prepend(HANDLERS)
    assert pid(child) != before


if sys.platform != "win32":  # which cannot freeze a process with a signal

    def test_a_frozen_child_cannot_block_sending(
        child: Child, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(child_module, "START_SECONDS", 1)
        os.kill(pid(child), signal.SIGSTOP)
        started = time.monotonic()
        outcome = child.run(job("echo", "x" * 1_000_000))
        assert outcome is not None
        assert outcome.error_type == "process_died"
        assert time.monotonic() - started < 5


def test_a_module_that_cannot_be_imported_is_reported(caplog: pytest.LogCaptureFixture) -> None:
    child = Child(["no_such_module"], uuid4())
    deadline = time.monotonic() + 30
    while "ended before it was ready" not in caplog.text:
        assert not child.wait_until_ready()
        assert time.monotonic() < deadline
    child.kill()


def test_killing_the_worker_also_ends_its_children(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    script = tmp_path / "worker.py"
    script.write_text(
        """
import sys
from uuid import uuid4
from taskflow.engine.claim import Claim
from taskflow.worker.child import Child

if __name__ == "__main__":
    sys.path.append(sys.argv[2])
    child = Child(["sample_handlers"], uuid4())
    while not child.wait_until_ready():
        pass
    child.run(Claim(uuid4(), 1, "busy", sys.argv[1], 60))
"""
    )
    worker = subprocess.Popen([sys.executable, str(script), str(beat), str(HANDLERS)])  # noqa: S603
    try:
        deadline = time.monotonic() + 30
        while not beat.exists():
            assert worker.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        worker.kill()
        worker.wait()
    time.sleep(1)
    size = beat.stat().st_size
    time.sleep(1)
    assert beat.stat().st_size == size  # the handler is no longer writing
