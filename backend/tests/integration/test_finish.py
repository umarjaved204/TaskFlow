from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select, update

from taskflow.db.models import Job, JobAttempt
from taskflow.domain.states import JobStatus
from taskflow.engine.claim import Claim, claim
from taskflow.engine.finish import Outcome, finish

type AddJobs = Callable[..., set[str]]


def stored(engine: Engine, job_id: UUID) -> tuple[Any, Any]:
    """The job and its only attempt."""
    with engine.connect() as connection:
        job = connection.execute(select(Job.__table__).where(Job.id == job_id)).one()
        query = select(JobAttempt.__table__).where(JobAttempt.job_id == job_id)
        return job, connection.execute(query).one()


@pytest.fixture
def mine(
    engine: Engine, worker_engine: Engine, queue_id: UUID, worker_id: UUID, add_jobs: AddJobs
) -> Claim:
    claimed = claim(worker_engine, worker_id, UUID(add_jobs(engine, queue_id).pop()))
    assert claimed is not None
    return claimed


@pytest.mark.parametrize("result", [{"sent": [1, 2.5, None]}, None])
def test_a_result_is_stored_and_the_lease_ends(
    engine: Engine, worker_engine: Engine, mine: Claim, result: object
) -> None:
    assert finish(worker_engine, mine, Outcome(result))
    job, attempt = stored(engine, mine.job_id)
    assert (job.status, job.result, job.lease_expires_at) == ("completed", result, None)
    assert attempt.finished_at > attempt.started_at
    assert (attempt.error_type, attempt.error_message) == (None, None)


def test_an_error_fails_the_job(engine: Engine, worker_engine: Engine, mine: Claim) -> None:
    assert finish(worker_engine, mine, Outcome(error_type="ValueError", error_message="no"))
    job, attempt = stored(engine, mine.job_id)
    assert (job.status, job.result, job.lease_expires_at) == ("failed", None, None)
    assert (attempt.error_type, attempt.error_message) == ("ValueError", "no")
    assert attempt.finished_at is not None


@pytest.mark.parametrize("outcome", [Outcome("late"), Outcome(None, "E", "late")], ids=str)
@pytest.mark.parametrize(
    "change",
    [
        {"attempt": 2},  # another worker has claimed it since
        {"status": JobStatus.QUEUED},
        {"status": JobStatus.COMPLETED, "finished_at": func.now()},
        {"status": JobStatus.FAILED, "finished_at": func.now()},
    ],
    ids=str,
)
def test_a_write_from_an_attempt_that_lost_the_job_changes_nothing(
    engine: Engine, worker_engine: Engine, mine: Claim, outcome: Outcome, change: dict[str, Any]
) -> None:
    with engine.begin() as connection:
        connection.execute(update(Job).where(Job.id == mine.job_id).values(**change))
    before = stored(engine, mine.job_id)
    assert not finish(worker_engine, mine, outcome)
    assert stored(engine, mine.job_id) == before


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("a\0b", "a�b"),
        ("half \ud800 pair", "half ? pair"),
        ("é" * 2000, "é" * 2000),
        ("x" * 5_000_000, "x" * 1999 + "…"),
        ("\0" * 5_000_000, "�" * 1999 + "…"),
        ("", ""),
    ],
    ids=["nul", "surrogate", "longest", "huge", "huge nul", "empty"],
)
def test_any_error_can_be_stored(
    engine: Engine, worker_engine: Engine, mine: Claim, message: str, expected: str
) -> None:
    assert finish(worker_engine, mine, Outcome(None, "E\0" + "x" * 300, message))
    job, attempt = stored(engine, mine.job_id)
    assert job.status == "failed"
    assert attempt.error_message == expected
    assert attempt.error_type == "E�" + "x" * 197 + "…"
