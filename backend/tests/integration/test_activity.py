"""The numbers of the overview and the analytics, against attempts worked out by hand."""

from collections.abc import Callable
from datetime import timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, event, func, insert, text, update
from sqlalchemy.orm import Session

from taskflow.db.models import Job, JobAttempt, Worker
from taskflow.domain.states import FINISHED, AttemptOutcome, JobStatus
from taskflow.engine.claim import claim
from taskflow.services.activity import Period, analytics, overview

type AddJobs = Callable[..., set[str]]
type AddAttempt = Callable[..., None]


@pytest.fixture(autouse=True)
def nothing_else(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE applications, workers CASCADE"))


@pytest.fixture
def add_attempt(
    engine: Engine, nothing_else: None, worker_id: UUID, queue_id: UUID, add_jobs: AddJobs
) -> AddAttempt:
    """A function that adds an attempt which ended some minutes ago, after waiting and running
    for the given seconds."""

    def add(minutes_ago: float, outcome: str, waiting: float = 0, running: float = 0) -> None:
        (job_id,) = add_jobs(engine, queue_id)
        finished = func.now() - timedelta(minutes=minutes_ago)
        with engine.begin() as connection:
            connection.execute(
                insert(JobAttempt).values(
                    job_id=UUID(job_id),
                    attempt=1,
                    worker_id=worker_id,
                    ready_at=finished - timedelta(seconds=running + waiting),
                    started_at=finished - timedelta(seconds=running),
                    finished_at=finished,
                    outcome=AttemptOutcome(outcome),
                )
            )

    return add


def test_analytics_match_numbers_worked_out_by_hand(
    engine: Engine, add_attempt: AddAttempt
) -> None:
    # In the last bucket of 5 minutes: waits of 1, 2 and 9 s, and runs of 10, 20 and 60 s.
    add_attempt(1, "completed", 1, 20)
    add_attempt(2, "completed", 2, 10)
    add_attempt(3, "failed", 9, 60)
    # In the one that starts 25 minutes ago.
    add_attempt(22, "failed", 4, 30)
    # In neither number, and their times do not count.
    add_attempt(2, "released", 500, 500)
    add_attempt(2, "cancelled", 500, 500)
    # Before the hour.
    add_attempt(61, "completed", 500, 500)

    with Session(engine) as session:
        found = analytics(session, Period.HOUR)

    total = found.total
    assert (total.completed, total.failed) == (2, 2)
    # Waits of 1, 2, 4, 9 and runs of 10, 20, 30, 60. The 95th percentile is at position 2.85.
    assert float(total.waiting_median) == pytest.approx(3)
    assert float(total.waiting_p95) == pytest.approx(4 + 0.85 * 5)
    assert float(total.running_median) == pytest.approx(25)
    assert float(total.running_p95) == pytest.approx(30 + 0.85 * 30)

    assert [(b.completed, b.failed) for b in found.buckets] == [(0, 0)] * 7 + [(0, 1)] + [
        (0, 0)
    ] * 3 + [(2, 1)]
    last: Any = found.buckets[-1]
    assert (last.waiting_median, last.running_median) == (pytest.approx(2), pytest.approx(20))
    assert last.running_p95 == pytest.approx(20 + 0.9 * 40)
    assert found.buckets[0].waiting_median is None


@pytest.mark.parametrize(
    ("period", "inside", "outside", "length"),
    [
        (Period.HOUR, 59, 61, timedelta(minutes=5)),
        (Period.DAY, 24 * 60 - 1, 24 * 60 + 1, timedelta(hours=1)),
        (Period.WEEK, 7 * 24 * 60 - 1, 7 * 24 * 60 + 1, timedelta(days=1)),
    ],
)
def test_the_buckets_cover_exactly_the_period(
    engine: Engine,
    add_attempt: AddAttempt,
    period: Period,
    inside: int,
    outside: int,
    length: timedelta,
) -> None:
    add_attempt(inside, "completed")
    add_attempt(outside, "completed")
    with Session(engine) as session:
        buckets: Any = analytics(session, period).buckets
    assert [bucket.completed for bucket in buckets] == [1] + [0] * (len(buckets) - 1)
    assert all(bucket.end - bucket.start == length for bucket in buckets)
    assert all(a.end == b.start for a, b in pairwise(buckets))


def test_the_overview_counts_unfinished_jobs_and_the_last_hour(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs, add_attempt: AddAttempt
) -> None:
    for count, status in enumerate(JobStatus, start=1):
        ids = [UUID(job_id) for job_id in add_jobs(engine, queue_id, count)]
        with engine.begin() as connection:
            connection.execute(
                update(Job)
                .where(Job.id.in_(ids))
                .values(status=status, finished_at=func.now() if status in FINISHED else None)
            )
    add_attempt(5, "completed")  # each of these also adds a pending job
    add_attempt(59, "completed")
    add_attempt(59, "failed")
    add_attempt(1, "released")
    add_attempt(1, "cancelled")
    add_attempt(61, "failed")
    with Session(engine) as session:
        found = overview(session)
    assert found.unfinished == {
        "scheduled": 1,
        "pending": 2 + 6,
        "queued": 3,
        "running": 4,
        "retrying": 5,
    }
    assert (found.completed, found.failed) == (2, 1)


def test_slots_add_up_the_workers_that_are_alive(
    engine: Engine, queue_id: UUID, add_jobs: AddJobs
) -> None:
    long_ago = func.now() - timedelta(minutes=5)
    reports: dict[str, dict[str, Any]] = {
        "active": {},
        "draining": {"stopping_at": func.now()},
        "dead": {"last_seen_at": long_ago},
        "stopped": {"stopped_at": func.now()},
    }
    ids = {}
    with engine.begin() as connection:
        for slots, (host, report) in zip((4, 2, 8, 16), reports.items(), strict=True):
            ids[host] = connection.scalar(
                insert(Worker).values(host=host, slots=slots, **report).returning(Worker.id)
            )
    for host in ("active", "active", "draining", "dead"):
        (job_id,) = add_jobs(engine, queue_id)
        worker_id = ids[host]
        assert worker_id is not None
        assert claim(engine, worker_id, UUID(job_id)) is not None
    with Session(engine) as session:
        found = overview(session)
    assert (found.workers, found.busy, found.slots) == (2, 3, 6)


def test_the_queries_use_the_indexes(engine: Engine, queue_id: UUID, worker_id: UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO jobs (application_id, queue_id, task, payload, status,"
                " timeout_seconds, max_retries, attempt, finished_at)"
                " SELECT application_id, id, 't', '{}',"
                " CASE WHEN n % 100 = 0 THEN 'pending' ELSE 'completed' END, 60, 0, 1,"
                " CASE WHEN n % 100 <> 0 THEN now() END"
                " FROM queues, generate_series(1, 20000) n WHERE id = :queue"
            ),
            {"queue": queue_id},
        )
        connection.execute(
            text(
                "INSERT INTO job_attempts"
                " (job_id, attempt, worker_id, ready_at, started_at, finished_at, outcome)"
                " SELECT id, 1, :worker, t, t, t, 'completed' FROM"
                " (SELECT id, now() - random() * interval '90 days' AS t FROM jobs) AS j"
            ),
            {"worker": worker_id},
        )
        connection.execute(text("ANALYZE jobs, job_attempts"))

    sent: list[tuple[str, Any]] = []

    def remember(_c: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        if statement.startswith("SELECT"):
            sent.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", remember)
    with Session(engine) as session:
        overview(session)
        analytics(session, Period.HOUR)
    event.remove(engine, "before_cursor_execute", remember)
    with engine.connect() as connection:
        plans = "\n".join(
            row[0]
            for statement, parameters in sent
            for row in connection.exec_driver_sql(f"EXPLAIN {statement}", parameters)
        )
    assert "ix_jobs_unfinished" in plans
    assert plans.count("ix_job_attempts_finished_at") >= 2
    assert "Seq Scan on job" not in plans, plans
