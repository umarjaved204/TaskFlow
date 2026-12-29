from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BindParameter,
    ColumnElement,
    DateTime,
    Row,
    bindparam,
    case,
    func,
    literal,
    select,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import InstrumentedAttribute, Session

from taskflow.db.models import Job, Queue
from taskflow.domain.states import UNFINISHED, JobStatus


def is_full(session: Session, application_id: UUID, limit: int) -> bool:
    """Whether the application has as many unfinished jobs as it may have. With 0, it never has.

    Takes no lock, so submissions do not wait for each other. Those sent together can all see the
    last free place, and so pass the limit by a few jobs.
    """
    if not limit:
        return False
    # Written into the query, or a prepared one could not use the index of unfinished jobs.
    unfinished: BindParameter[Any] = bindparam(
        "unfinished", sorted(UNFINISHED), expanding=True, literal_execute=True
    )
    # Counts them all. With a LIMIT, Postgres may hope to find enough soon, and then read all of the
    # application's finished jobs instead of the index.
    count = select(func.count()).where(
        Job.application_id == application_id, Job.status.in_(unfinished)
    )
    return session.scalars(count).one() >= limit


def insert_job(
    session: Session,
    queue: Queue,
    *,
    task: str,
    payload: object,
    timeout_seconds: int | None,
    max_retries: int | None,
    priority: int,
    run_at: datetime | None = None,
    idempotency_key: str | None = None,
    request_hash: bytes | None = None,
    schedule_id: UUID | None = None,
    scheduled_for: datetime | None = None,
    returning: Sequence[ColumnElement[Any] | InstrumentedAttribute[Any]] = (Job.id,),
) -> Row[*tuple[Any, ...]] | None:
    """Store a job and return these columns. Every new one comes through here, from a client or from
    a schedule.

    Returns None, storing nothing, if the idempotency key or the schedule's run time already has a
    job. If another transaction is creating that job, this waits until it commits or rolls back.
    A run_at that has passed means now.
    """
    due = literal(run_at, DateTime(timezone=True))
    return session.execute(
        insert(Job)
        .values(
            application_id=queue.application_id,
            queue_id=queue.id,
            task=task,
            payload=payload,
            # By the database's clock, like everything that decides when a job starts.
            status=case(
                (due > func.now(), literal(JobStatus.SCHEDULED, Job.status.type)),
                else_=literal(JobStatus.PENDING, Job.status.type),
            ),
            ready_at=func.greatest(due, func.now()),  # which ignores a null
            timeout_seconds=timeout_seconds or queue.default_timeout_seconds,
            max_retries=queue.max_retries if max_retries is None else max_retries,  # 0 is a choice
            priority=priority,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            schedule_id=schedule_id,
            scheduled_for=scheduled_for,
        )
        .on_conflict_do_nothing()
        .returning(*returning)
    ).one_or_none()
