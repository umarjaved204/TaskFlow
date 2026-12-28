from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, ScalarSelect, func, select, update
from sqlalchemy.orm import Session

from taskflow.db.models import Job, Queue
from taskflow.domain.states import JobStatus
from taskflow.services import audit
from taskflow.services.applications import lock_application
from taskflow.services.errors import ConflictError, NotFoundError, QueueLimitError


def create_queue(
    session: Session,
    application_id: UUID,
    name: str,
    *,
    default_timeout_seconds: int,
    max_retries: int,
    retry_initial_delay_seconds: int,
    retry_multiplier: float,
    retry_max_delay_seconds: int,
    concurrency_limit: int | None,
    limit: int,
    actor: str,
) -> Queue:
    lock_application(session, application_id)
    names = session.scalars(select(Queue.name).where(Queue.application_id == application_id)).all()
    if name in names:
        raise ConflictError(f"A queue named {name!r} already exists.")
    if len(names) >= limit:
        raise QueueLimitError(f"An application can have at most {limit} queue(s).")
    settings = {
        "default_timeout_seconds": default_timeout_seconds,
        "max_retries": max_retries,
        "retry_initial_delay_seconds": retry_initial_delay_seconds,
        "retry_multiplier": retry_multiplier,
        "retry_max_delay_seconds": retry_max_delay_seconds,
        "concurrency_limit": concurrency_limit,
    }
    queue = Queue(application_id=application_id, name=name, **settings)
    session.add(queue)
    session.flush()
    audit.record(
        session,
        application_id,
        actor=actor,
        action="queue.create",
        target=f"queue:{name}",
        settings=settings,
    )
    return queue


def get_queue(session: Session, application_id: UUID, name: str) -> Queue:
    queue = session.scalar(
        select(Queue).where(Queue.application_id == application_id, Queue.name == name)
    )
    if queue is None:
        raise NotFoundError("There is no such queue.")
    return queue


def list_queues(session: Session, application_id: UUID) -> Sequence[Queue]:
    return session.scalars(
        select(Queue).where(Queue.application_id == application_id).order_by(Queue.name)
    ).all()


def _count(status: JobStatus) -> ScalarSelect[int]:
    # One status at a time, because each has a partial index. Together they would use none.
    return (
        select(func.count())
        .where(Job.queue_id == Queue.id, Job.status == status)
        .correlate(Queue)
        .scalar_subquery()
    )


def list_queues_with_counts(
    session: Session, application_id: UUID
) -> Sequence[Row[*tuple[Any, ...]]]:
    """Waiting jobs could start now. Those that are scheduled or retrying are not counted."""
    return session.execute(
        select(
            *Queue.__table__.columns,
            (_count(JobStatus.PENDING) + _count(JobStatus.QUEUED)).label("waiting"),
            _count(JobStatus.RUNNING).label("running"),
        )
        .where(Queue.application_id == application_id)
        .order_by(Queue.name)
    ).all()


def _change(
    session: Session,
    application_id: UUID,
    name: str,
    *conditions: ColumnElement[bool],
    actor: str,
    action: str,
    values: Mapping[str, object],
    settings: Mapping[str, object] | None = None,
) -> Queue:
    # This waits for claims that have begun, because they lock the queue.
    changed = session.scalar(
        update(Queue)
        .where(Queue.application_id == application_id, Queue.name == name, *conditions)
        .values(**values)
        .returning(Queue.id)
    )
    if changed is not None:
        audit.record(
            session,
            application_id,
            actor=actor,
            action=action,
            target=f"queue:{name}",
            settings=settings,
        )
    return get_queue(session, application_id, name)


def update_queue(
    session: Session, application_id: UUID, name: str, *, actor: str, changes: Mapping[str, object]
) -> Queue:
    """Change only the given columns. Jobs keep the settings they copied when submitted."""
    if not changes:
        return get_queue(session, application_id, name)
    return _change(
        session,
        application_id,
        name,
        actor=actor,
        action="queue.update",
        values=changes,
        settings=changes,
    )


def pause_queue(session: Session, application_id: UUID, name: str, *, actor: str) -> Queue:
    """Once this is committed, no job in the queue starts. The time of the first pause counts."""
    return _change(
        session,
        application_id,
        name,
        Queue.paused_at.is_(None),
        actor=actor,
        action="queue.pause",
        values={"paused_at": func.now()},
    )


def resume_queue(session: Session, application_id: UUID, name: str, *, actor: str) -> Queue:
    return _change(
        session,
        application_id,
        name,
        Queue.paused_at.is_not(None),
        actor=actor,
        action="queue.resume",
        values={"paused_at": None},
    )
