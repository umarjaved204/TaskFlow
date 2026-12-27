from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taskflow.db.models import Application, Queue
from taskflow.services import audit
from taskflow.services.errors import ConflictError, NotFoundError
from taskflow.services.paging import newest_first


def create_application(session: Session, name: str, *, actor: str) -> Application:
    application = Application(name=name)
    session.add(application)
    try:
        session.flush()
    except IntegrityError as error:
        raise ConflictError(f"An application named {name!r} already exists.") from error
    audit.record(
        session,
        application.id,
        actor=actor,
        action="application.create",
        target=f"application:{application.id}",
    )
    return application


def find_application(session: Session, name: str) -> UUID:
    application_id = session.scalar(select(Application.id).where(Application.name == name))
    if application_id is None:
        raise NotFoundError(f"There is no application named {name!r}.")
    return application_id


def get_application(session: Session, application_id: UUID) -> Application:
    application = session.get(Application, application_id)
    if application is None:
        raise NotFoundError("There is no such application.")
    return application


def list_applications(
    session: Session, *, before: UUID | None, limit: int
) -> Sequence[Application]:
    return session.scalars(newest_first(select(Application), Application.id, before, limit)).all()


def disable_application(session: Session, application_id: UUID, *, actor: str) -> None:
    """Once this is committed, no job of the application starts. Running ones carry on.

    Its keys are refused, and its schedules create no more jobs. Repeating this is harmless.
    """
    lock_application(session, application_id)  # so that no queue is added meanwhile
    # A claim holds its queue's lock while it looks at the application. So this waits for claims
    # that have begun, and later ones wait for this.
    session.execute(
        select(Queue.id)
        .where(Queue.application_id == application_id)
        .order_by(Queue.id)
        .with_for_update(key_share=True)
    )
    disabled = session.scalar(
        update(Application)
        .where(Application.id == application_id, Application.disabled_at.is_(None))
        .values(disabled_at=func.now())
        .returning(Application.id)
    )
    if disabled is not None:
        audit.record(
            session,
            application_id,
            actor=actor,
            action="application.disable",
            target=f"application:{application_id}",
        )


def enable_application(session: Session, application_id: UUID, *, actor: str) -> None:
    """Carry on. A schedule that came due meanwhile fires once, as after any downtime."""
    enabled = session.scalar(
        update(Application)
        .where(Application.id == application_id, Application.disabled_at.is_not(None))
        .values(disabled_at=None)
        .returning(Application.id)
    )
    if enabled is not None:
        audit.record(
            session,
            application_id,
            actor=actor,
            action="application.enable",
            target=f"application:{application_id}",
        )


def lock_application(session: Session, application_id: UUID) -> None:
    """Let one request at a time count what the application has and add to it.

    Otherwise two could both see room for one more. The lock does not hold up inserts that only
    refer to the application, such as a new API key.
    """
    session.execute(
        select(Application.id)
        .where(Application.id == application_id)
        .with_for_update(key_share=True)
    )
