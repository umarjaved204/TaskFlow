from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row, select
from sqlalchemy.orm import Session

from taskflow.db.models import Job, Queue
from taskflow.domain.json_values import check_size
from taskflow.domain.states import JobStatus
from taskflow.services.errors import NotFoundError
from taskflow.services.queues import get_queue

type JobRow = Row[*tuple[Any, ...]]

# Everything except the payload, which can be large.
_SUMMARY = (
    Job.id,
    Queue.name.label("queue"),
    Job.task,
    Job.status,
    Job.timeout_seconds,
    Job.ready_at,
    Job.created_at,
)


def submit_job(
    session: Session,
    application_id: UUID,
    *,
    queue: str,
    task: str,
    payload: object,
    timeout_seconds: int | None,
) -> JobRow:
    """Store a job. The payload must already have passed check_json."""
    check_size(payload)
    target = get_queue(session, application_id, queue)
    job = Job(
        application_id=application_id,
        queue_id=target.id,
        task=task,
        payload=payload,
        status=JobStatus.PENDING,
        timeout_seconds=timeout_seconds or target.default_timeout_seconds,
    )
    session.add(job)
    session.flush()
    return get_job(session, application_id, job.id)


def get_job(session: Session, application_id: UUID, job_id: UUID) -> JobRow:
    row = session.execute(
        select(*_SUMMARY, Job.payload)
        .join(Queue, Queue.id == Job.queue_id)
        .where(Job.id == job_id, Job.application_id == application_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("There is no such job.")
    return row


def list_jobs(
    session: Session,
    application_id: UUID,
    *,
    queue: str | None,
    status: JobStatus | None,
    before: UUID | None,
    limit: int,
) -> Sequence[JobRow]:
    """Newest first. IDs sort by creation time, so "before" is a position that stays put."""
    query = (
        select(*_SUMMARY)
        .join(Queue, Queue.id == Job.queue_id)
        .where(Job.application_id == application_id)
        .order_by(Job.id.desc())
        .limit(limit)
    )
    if queue is not None:
        query = query.where(Job.queue_id == get_queue(session, application_id, queue).id)
    if status is not None:
        query = query.where(Job.status == status)
    if before is not None:
        query = query.where(Job.id < before)
    return session.execute(query).all()
