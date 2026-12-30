"""What covers every application: activity, the workers and the audit log."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from psycopg.errors import QueryCanceled
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from taskflow.api.admin.auth import AdminRoute
from taskflow.api.admin.paging import Limit, Page, to_page
from taskflow.api.errors import ErrorBody
from taskflow.domain.states import JobStatus, WorkerState
from taskflow.services import activity, audit, workers
from taskflow.services.activity import Period

router = APIRouter(
    tags=["admin"],
    route_class=AdminRoute,
    responses={status: {"model": ErrorBody} for status in (401, 422)},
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
    queues: list[str] | None = Field(
        description="The only queues it serves, as application/queue; null if it serves every queue"
    )
    jobs: list[RunningJob] = Field(description="The jobs in the busy slots, longest running first")
    started_at: datetime
    last_seen_at: datetime


class AuditRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    actor: str
    action: str
    target: str
    application_id: UUID | None = Field(description="Null on records from older versions")
    application: str | None = Field(description="The application's name")
    settings: Any = Field(description="What was sent to create or change the target, if anything")
    created_at: datetime


class OverviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    unfinished: dict[JobStatus, int] = Field(description="Jobs in each unfinished state")
    completed: int = Field(description="Attempts that succeeded in the last hour")
    failed: int = Field(description="Attempts that failed in the last hour")
    workers: int = Field(description="Workers that are active or draining")
    busy: int = Field(description="Slots of those workers that are running a job")
    slots: int


class Stats(BaseModel):
    """Attempts that succeeded or failed. The times are in seconds, and null without attempts."""

    model_config = ConfigDict(from_attributes=True)

    completed: int
    failed: int
    waiting_median: float | None
    waiting_p95: float | None
    running_median: float | None
    running_p95: float | None


class Bucket(Stats):
    start: datetime
    end: datetime


class AnalyticsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    total: Stats
    buckets: list[Bucket] = Field(description="Equal parts of the period, oldest first")


@router.get("/overview")
def get_overview(request: Request) -> OverviewOut:
    """What is happening now, and how the attempts of the last hour ended."""
    with Session(request.app.state.engine) as session:
        return OverviewOut.model_validate(activity.overview(session))


@router.get("/analytics", responses={503: {"model": ErrorBody}})
def get_analytics(request: Request, period: Period = Period.DAY) -> AnalyticsOut:
    """How the attempts that finished in the period up to now went."""
    with Session(request.app.state.engine) as session:
        try:
            return AnalyticsOut.model_validate(activity.analytics(session, period))
        except OperationalError as error:
            if isinstance(error.orig, QueryCanceled):
                raise HTTPException(503, "The analytics took too long to work out.") from error
            raise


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
