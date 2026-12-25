from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taskflow.db.models import Queue
from taskflow.services.errors import ConflictError, NotFoundError


def create_queue(
    session: Session, application_id: UUID, name: str, *, default_timeout_seconds: int
) -> Queue:
    queue = Queue(
        application_id=application_id, name=name, default_timeout_seconds=default_timeout_seconds
    )
    session.add(queue)
    try:
        session.flush()
    except IntegrityError as error:
        raise ConflictError(f"A queue named {name!r} already exists.") from error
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
