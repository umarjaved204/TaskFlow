from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, delete, func, select, update
from sqlalchemy.orm import Session

from taskflow.db.models import Queue, Schedule
from taskflow.domain.cron import next_run
from taskflow.domain.json_values import check_size
from taskflow.domain.states import Overlap
from taskflow.services import audit
from taskflow.services.applications import lock_application
from taskflow.services.errors import ConflictError, NotFoundError, ScheduleLimitError
from taskflow.services.queues import get_queue

type ScheduleRow = Row[*tuple[Any, ...]]

# Everything except the payload, which can be large.
_SUMMARY = (
    Schedule.name,
    Schedule.cron,
    Schedule.timezone,
    Queue.name.label("queue"),
    Schedule.task,
    Schedule.timeout_seconds,
    Schedule.max_retries,
    Schedule.priority,
    Schedule.overlap,
    Schedule.next_run_at,
    Schedule.paused_at,
    Schedule.created_at,
)


def create_schedule(
    session: Session,
    application_id: UUID,
    name: str,
    *,
    cron: str,
    timezone: str,
    queue: str,
    task: str,
    payload: object,
    timeout_seconds: int | None,
    max_retries: int | None,
    priority: int,
    overlap: Overlap,
    limit: int,
    actor: str,
) -> ScheduleRow:
    """The payload must already have passed check_json, and the cron expression next_run."""
    check_size(payload)
    lock_application(session, application_id)
    names = session.scalars(
        select(Schedule.name).where(Schedule.application_id == application_id)
    ).all()
    if name in names:
        raise ConflictError(f"A schedule named {name!r} already exists.")
    if len(names) >= limit:
        raise ScheduleLimitError(f"An application can have at most {limit} schedule(s).")
    settings = {
        "cron": cron,
        "timezone": timezone,
        "task": task,
        "timeout_seconds": timeout_seconds,
        "max_retries": max_retries,
        "priority": priority,
        "overlap": overlap,
    }
    session.add(
        Schedule(
            application_id=application_id,
            queue_id=get_queue(session, application_id, queue).id,
            name=name,
            payload=payload,
            next_run_at=next_run(cron, timezone, _now(session)),
            **settings,
        )
    )
    session.flush()
    audit.record(
        session,
        application_id,
        actor=actor,
        action="schedule.create",
        target=f"schedule:{name}",
        settings={"queue": queue, **settings},
    )
    return get_schedule(session, application_id, name)


def _now(session: Session) -> datetime:
    """The database's clock, which also decides when a schedule is due."""
    return session.execute(select(func.now())).scalar_one()


def get_schedule(session: Session, application_id: UUID, name: str) -> ScheduleRow:
    row = session.execute(
        select(*_SUMMARY, Schedule.payload)
        .join(Queue, Queue.id == Schedule.queue_id)
        .where(Schedule.application_id == application_id, Schedule.name == name)
    ).one_or_none()
    if row is None:
        raise NotFoundError("There is no such schedule.")
    return row


def list_schedules(session: Session, application_id: UUID) -> Sequence[ScheduleRow]:
    return session.execute(
        select(*_SUMMARY)
        .join(Queue, Queue.id == Schedule.queue_id)
        .where(Schedule.application_id == application_id)
        .order_by(Schedule.name)
    ).all()


def pause_schedule(session: Session, application_id: UUID, name: str, *, actor: str) -> ScheduleRow:
    """The time of the first pause counts."""
    paused = session.scalar(
        update(Schedule)
        .where(
            Schedule.application_id == application_id,
            Schedule.name == name,
            Schedule.paused_at.is_(None),
        )
        .values(paused_at=func.now(), next_run_at=None)
        .returning(Schedule.id)
    )
    if paused is not None:
        audit.record(
            session, application_id, actor=actor, action="schedule.pause", target=f"schedule:{name}"
        )
    return get_schedule(session, application_id, name)


def resume_schedule(
    session: Session, application_id: UUID, name: str, *, actor: str
) -> ScheduleRow:
    """Carry on from now. Runs missed while it was paused are not made up."""
    # Only if it is paused. Otherwise this could move a run that is due, and lose it.
    paused = session.execute(
        select(Schedule.id, Schedule.cron, Schedule.timezone)
        .where(
            Schedule.application_id == application_id,
            Schedule.name == name,
            Schedule.paused_at.is_not(None),
        )
        .with_for_update()
    ).one_or_none()
    if paused is not None:
        session.execute(
            update(Schedule)
            .where(Schedule.id == paused.id)
            .values(
                paused_at=None, next_run_at=next_run(paused.cron, paused.timezone, _now(session))
            )
        )
        audit.record(
            session,
            application_id,
            actor=actor,
            action="schedule.resume",
            target=f"schedule:{name}",
        )
    return get_schedule(session, application_id, name)


def delete_schedule(session: Session, application_id: UUID, name: str, *, actor: str) -> None:
    deleted = session.scalar(
        delete(Schedule)
        .where(Schedule.application_id == application_id, Schedule.name == name)
        .returning(Schedule.id)
    )
    if deleted is None:
        raise NotFoundError("There is no such schedule.")
    audit.record(
        session, application_id, actor=actor, action="schedule.delete", target=f"schedule:{name}"
    )
