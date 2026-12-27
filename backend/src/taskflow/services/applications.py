from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taskflow.db.models import Application
from taskflow.services import audit
from taskflow.services.errors import ConflictError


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
