from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taskflow.db.models import Application, AuditRecord
from taskflow.services.errors import ConflictError


def create_application(session: Session, name: str, *, actor: str) -> Application:
    application = Application(name=name)
    session.add(application)
    try:
        session.flush()
    except IntegrityError as error:
        raise ConflictError(f"An application named {name!r} already exists.") from error
    session.add(
        AuditRecord(
            actor=actor, action="application.create", target=f"application:{application.id}"
        )
    )
    return application
