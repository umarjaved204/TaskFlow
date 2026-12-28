"""What belongs to no single application: the workers and the audit log."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from taskflow.api.admin.paging import Limit, Page, to_page
from taskflow.api.errors import ErrorBody
from taskflow.domain.states import WorkerState
from taskflow.services import audit, workers

router = APIRouter(
    tags=["admin"], responses={status: {"model": ErrorBody} for status in (401, 422)}
)


class RunningJob(BaseModel):
    id: UUID
    application_id: UUID
    task: str


class WorkerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    host: str
    state: WorkerState
    busy: int = Field(description="Slots that are running a job")
    slots: int
    jobs: list[RunningJob] = Field(description="The jobs in the busy slots, longest running first")
    started_at: datetime
    last_seen_at: datetime


class AuditRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    actor: str
    action: str
    target: str
    application_id: UUID | None = Field(description="Null on records from before Stage 5")
    application: str | None = Field(description="The application's name")
    settings: Any = Field(description="What was sent to create or change the target, if anything")
    created_at: datetime


@router.get("/workers")
def list_workers(
    request: Request, cursor: UUID | None = None, limit: Limit = 50
) -> Page[WorkerOut]:
    """List the workers seen in the last 24 hours, newest first, also if they have stopped."""
    with Session(request.app.state.engine) as session:
        found = workers.list_workers(session, before=cursor, limit=limit + 1)
    return to_page(WorkerOut, found, limit)


@router.get("/audit")
def list_audit_records(
    request: Request,
    application_id: UUID | None = None,
    cursor: UUID | None = None,
    limit: Limit = 50,
) -> Page[AuditRecordOut]:
    """List who changed what, newest first."""
    with Session(request.app.state.engine) as session:
        found = audit.list_records(
            session, application_id=application_id, before=cursor, limit=limit + 1
        )
    return to_page(AuditRecordOut, found, limit)
