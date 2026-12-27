from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, case, func, literal
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from taskflow.db.models import Job, Queue
from taskflow.domain.states import JobStatus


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
) -> UUID | None:
    """Store a job. Every new one comes through here, from a client or from a schedule.

    Returns None, storing nothing, if the idempotency key or the schedule's run time already has a
    job. If another transaction is creating that job, this waits until it commits or rolls back.
    A run_at that has passed means now.
    """
    due = literal(run_at, DateTime(timezone=True))
    return session.scalar(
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
        .returning(Job.id)
    )
