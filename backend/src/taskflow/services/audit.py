from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from taskflow.db.models import AuditRecord


def record(
    session: Session,
    application_id: UUID,
    *,
    actor: str,
    action: str,
    target: str,
    settings: Mapping[str, object] | None = None,
) -> None:
    """Record a change in the transaction that makes it, so there is never one without the other.

    Do not call this for a request that changed nothing. Never pass a payload or a secret.
    """
    session.add(
        AuditRecord(
            application_id=application_id,
            actor=actor,
            action=action,
            target=target,
            settings=settings,
        )
    )
