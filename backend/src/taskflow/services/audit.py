from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row, select
from sqlalchemy.orm import Session

from taskflow.db.models import Application, AuditRecord
from taskflow.services.paging import newest_first


def record(
    session: Session,
    application_id: UUID | None,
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


def list_records(
    session: Session, *, application_id: UUID | None, before: UUID | None, limit: int
) -> Sequence[Row[*tuple[Any, ...]]]:
    query = select(
        AuditRecord.id,
        AuditRecord.actor,
        AuditRecord.action,
        AuditRecord.target,
        AuditRecord.application_id,
        Application.name.label("application"),
        AuditRecord.settings,
        AuditRecord.created_at,
    ).outerjoin(Application, Application.id == AuditRecord.application_id)
    if application_id is not None:
        query = query.where(AuditRecord.application_id == application_id)
    return session.execute(newest_first(query, AuditRecord.id, before, limit)).all()
