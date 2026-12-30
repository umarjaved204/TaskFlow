"""One application's queues, jobs and schedules.

Each route runs its /api/v1 counterpart, with the application from the address and the admin as the
actor. So both doors have the same rules and give the same answers. Only the list of queues says
more here: it also counts their jobs.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from taskflow.api.admin.applications import ACTOR, ChosenApplication
from taskflow.api.admin.auth import AdminRoute, demo_allowed
from taskflow.api.admin.paging import Limit
from taskflow.api.errors import ErrorBody
from taskflow.api.v1 import jobs, queues, schedules
from taskflow.domain.names import NAME_PATTERN
from taskflow.domain.states import JobStatus
from taskflow.services.queues import list_queues_with_counts

router = APIRouter(
    prefix="/applications/{application_id}",
    tags=["admin"],
    route_class=AdminRoute,
    responses={status: {"model": ErrorBody} for status in (401, 403, 404, 422)},
)

Name = Annotated[str, Path(pattern=NAME_PATTERN)]


class CountedQueueOut(queues.QueueOut):
    waiting: int = Field(description="Jobs that could start now: pending or queued")
    running: int


class CountedQueueList(BaseModel):
    items: list[CountedQueueOut]


@router.get("/queues")
@demo_allowed
def list_queues(request: Request, application: ChosenApplication) -> CountedQueueList:
    with Session(request.app.state.engine) as session:
        found = list_queues_with_counts(session, application.id)
    return CountedQueueList(items=[CountedQueueOut.model_validate(row) for row in found])


@router.get("/queues/{name}")
@demo_allowed
def get_queue(request: Request, application: ChosenApplication, name: Name) -> queues.QueueOut:
    return queues.get_queue(request, application.id, name)


@router.patch("/queues/{name}")
def update_queue(
    request: Request, application: ChosenApplication, name: Name, body: queues.QueueUpdate
) -> queues.QueueOut:
    """Change only the fields that are sent."""
    return queues.update_queue(request, application.id, ACTOR, name, body)


@router.post("/queues/{name}/pause")
def pause_queue(request: Request, application: ChosenApplication, name: Name) -> queues.QueueOut:
    return queues.pause_queue(request, application.id, ACTOR, name)


@router.post("/queues/{name}/resume")
def resume_queue(request: Request, application: ChosenApplication, name: Name) -> queues.QueueOut:
    return queues.resume_queue(request, application.id, ACTOR, name)


@router.get("/jobs")
@demo_allowed
def list_jobs(
    request: Request,
    application: ChosenApplication,
    queue: Annotated[str | None, Query(pattern=NAME_PATTERN)] = None,
    status: JobStatus | None = None,
    cursor: UUID | None = None,
    limit: Limit = 50,
) -> jobs.JobPage:
    """List jobs, newest first, without their payloads and results."""
    return jobs.list_jobs(request, application.id, queue, status, cursor, limit)


@router.get("/jobs/{job_id}")
@demo_allowed
def get_job(request: Request, application: ChosenApplication, job_id: UUID) -> jobs.JobOut:
    return jobs.get_job(request, application.id, job_id)


@router.get("/jobs/{job_id}/attempts")
@demo_allowed
def list_attempts(
    request: Request, application: ChosenApplication, job_id: UUID
) -> jobs.AttemptList:
    return jobs.list_attempts(request, application.id, job_id)


@router.post(
    "/jobs/{job_id}/cancel",
    responses={
        202: {"model": jobs.JobOut, "description": "It is running, and its worker will stop it"},
        409: {"model": ErrorBody, "description": "The job has already completed or failed"},
    },
)
def cancel_job(
    request: Request, response: Response, application: ChosenApplication, job_id: UUID
) -> jobs.JobOut:
    return jobs.cancel_job(request, response, application.id, ACTOR, job_id)


@router.post(
    "/jobs/{job_id}/retry",
    responses={409: {"model": ErrorBody, "description": "The job has not failed"}},
)
def retry_job(request: Request, application: ChosenApplication, job_id: UUID) -> jobs.JobOut:
    return jobs.retry_job(request, application.id, ACTOR, job_id)


@router.get("/schedules")
@demo_allowed
def list_schedules(request: Request, application: ChosenApplication) -> schedules.ScheduleList:
    return schedules.list_schedules(request, application.id)


@router.get("/schedules/{name}")
@demo_allowed
def get_schedule(
    request: Request, application: ChosenApplication, name: Name
) -> schedules.ScheduleOut:
    return schedules.get_schedule(request, application.id, name)


@router.post("/schedules/{name}/pause")
def pause_schedule(
    request: Request, application: ChosenApplication, name: Name
) -> schedules.ScheduleOut:
    return schedules.pause_schedule(request, application.id, ACTOR, name)


@router.post("/schedules/{name}/resume")
def resume_schedule(
    request: Request, application: ChosenApplication, name: Name
) -> schedules.ScheduleOut:
    return schedules.resume_schedule(request, application.id, ACTOR, name)


@router.delete("/schedules/{name}", status_code=204)
def delete_schedule(request: Request, application: ChosenApplication, name: Name) -> None:
    """Delete the schedule, but not its jobs."""
    schedules.delete_schedule(request, application.id, ACTOR, name)
