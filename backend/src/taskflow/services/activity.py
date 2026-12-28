"""What the whole platform is doing now, and what it did over a period."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, Integer, Row, cast, func, select, text, tuple_
from sqlalchemy.orm import Session

from taskflow.db.models import Job, JobAttempt
from taskflow.domain.states import UNFINISHED, AttemptOutcome, JobStatus, WorkerState
from taskflow.services.workers import list_workers

ANALYTICS_TIMEOUT_MS = 5000


class Period(StrEnum):
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"


# How each period is divided: the length and the number of its buckets.
_BUCKETS = {
    Period.HOUR: (timedelta(minutes=5), 12),
    Period.DAY: (timedelta(hours=1), 24),
    Period.WEEK: (timedelta(days=1), 7),
}


@dataclass(frozen=True)
class Overview:
    unfinished: dict[JobStatus, int]
    completed: int
    failed: int
    workers: int
    busy: int
    slots: int


@dataclass(frozen=True)
class Bucket:
    start: datetime
    end: datetime
    completed: int = 0
    failed: int = 0
    waiting_median: float | None = None
    waiting_p95: float | None = None
    running_median: float | None = None
    running_p95: float | None = None


@dataclass(frozen=True)
class Analytics:
    total: Row[*tuple[Any, ...]]
    buckets: Sequence[Bucket]


def _ended(outcome: Any) -> list[ColumnElement[int]]:
    """Released and cancelled attempts say nothing about how well jobs run, so they are left out."""
    return [
        func.count().filter(outcome == wanted).label(wanted.value)
        for wanted in (AttemptOutcome.COMPLETED, AttemptOutcome.FAILED)
    ]


def overview(session: Session) -> Overview:
    counts = {
        status: count
        for status, count in session.execute(
            select(Job.status, func.count()).where(Job.status.in_(UNFINISHED)).group_by(Job.status)
        )
    }
    ended = session.execute(
        select(*_ended(JobAttempt.outcome)).where(
            JobAttempt.finished_at >= func.now() - timedelta(hours=1)
        )
    ).one()
    alive = [
        worker
        for worker in list_workers(session)
        if worker.state in (WorkerState.ACTIVE, WorkerState.DRAINING)
    ]
    return Overview(
        unfinished={status: counts.get(status, 0) for status in JobStatus if status in UNFINISHED},
        completed=ended.completed,
        failed=ended.failed,
        workers=len(alive),
        busy=sum(worker.busy for worker in alive),
        slots=sum(worker.slots for worker in alive),
    )


def analytics(session: Session, period: Period) -> Analytics:
    """The buckets count back from now, so each covers the same length of time."""
    session.execute(text(f"SET LOCAL statement_timeout = {ANALYTICS_TIMEOUT_MS}"))
    length, number = _BUCKETS[period]
    now = session.scalars(select(func.now())).one()
    start = now - length * number
    seconds = func.extract("epoch", JobAttempt.finished_at - start)
    attempts = (
        select(
            cast(func.floor(seconds / length.total_seconds()), Integer).label("bucket"),
            JobAttempt.outcome,
            # Never below zero, although two transactions can overlap by a moment.
            func.greatest(
                func.extract("epoch", JobAttempt.started_at - JobAttempt.ready_at), 0
            ).label("waiting"),
            func.extract("epoch", JobAttempt.finished_at - JobAttempt.started_at).label("running"),
        )
        .where(
            JobAttempt.finished_at >= start,
            JobAttempt.finished_at < now,
            JobAttempt.outcome.in_([AttemptOutcome.COMPLETED, AttemptOutcome.FAILED]),
        )
        .subquery()
    ).c

    def percentile(fraction: float, column: ColumnElement[Any]) -> ColumnElement[Any]:
        return func.percentile_cont(fraction).within_group(column)

    rows = session.execute(
        select(
            attempts.bucket,
            *_ended(attempts.outcome),
            percentile(0.5, attempts.waiting).label("waiting_median"),
            percentile(0.95, attempts.waiting).label("waiting_p95"),
            percentile(0.5, attempts.running).label("running_median"),
            percentile(0.95, attempts.running).label("running_p95"),
        )
        # One row for each bucket that has attempts, and one for all of them, which has no bucket.
        .group_by(func.grouping_sets(tuple_(), tuple_(attempts.bucket)))
    ).all()
    found = {row.bucket: row for row in rows}
    buckets = []
    for index in range(number):
        values = found[index]._asdict() if index in found else {}
        values.pop("bucket", None)
        first = start + length * index
        buckets.append(Bucket(start=first, end=first + length, **values))
    return Analytics(total=found[None], buckets=buckets)
