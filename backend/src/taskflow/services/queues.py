from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from taskflow.db.models import Queue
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
) -> Queue:
    lock_application(session, application_id)
    names = session.scalars(select(Queue.name).where(Queue.application_id == application_id)).all()
    if name in names:
        raise ConflictError(f"A queue named {name!r} already exists.")
    if len(names) >= limit:
        raise QueueLimitError(f"An application can have at most {limit} queue(s).")
    queue = Queue(
        application_id=application_id,
        name=name,
        default_timeout_seconds=default_timeout_seconds,
        max_retries=max_retries,
        retry_initial_delay_seconds=retry_initial_delay_seconds,
        retry_multiplier=retry_multiplier,
        retry_max_delay_seconds=retry_max_delay_seconds,
        concurrency_limit=concurrency_limit,
    )
    session.add(queue)
    session.flush()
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


def update_queue(session: Session, application_id: UUID, name: str, **changes: object) -> Queue:
    """Change only the given columns. Jobs keep the settings they copied when submitted."""
    if changes:
        # This waits for claims that have begun, because they lock the queue.
        session.execute(
            update(Queue)
            .where(Queue.application_id == application_id, Queue.name == name)
            .values(**changes)
        )
    return get_queue(session, application_id, name)


def pause_queue(session: Session, application_id: UUID, name: str) -> Queue:
    """Once this is committed, no job in the queue starts. The time of the first pause counts."""
    return update_queue(
        session, application_id, name, paused_at=func.coalesce(Queue.paused_at, func.now())
    )


def resume_queue(session: Session, application_id: UUID, name: str) -> Queue:
    return update_queue(session, application_id, name, paused_at=None)
