from datetime import UTC, datetime
from functools import cache
from typing import Annotated, Any
from zoneinfo import available_timezones

from fastapi import APIRouter, Path, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from taskflow.api.auth import CurrentActor, CurrentApplication, KeyRoute
from taskflow.api.errors import ErrorBody
from taskflow.api.v1.jobs import JobSpec
from taskflow.domain.cron import next_run
from taskflow.domain.names import NAME_PATTERN
from taskflow.domain.states import Overlap
from taskflow.services import schedules

router = APIRouter(
    prefix="/schedules",
    route_class=KeyRoute,
    tags=["schedules"],
    responses={status: {"model": ErrorBody} for status in (401, 404, 422, 429)},
)

Name = Annotated[str, Path(pattern=NAME_PATTERN)]

_timezones = cache(available_timezones)  # it searches the disk every time


def _check_cron(value: str) -> str:
    value = " ".join(value.split())
    next_run(value, "UTC", datetime.now(UTC))
    return value


def _check_timezone(value: str) -> str:
    # Not by loading it: that accepts other spellings on some systems, and names of folders.
    if value not in _timezones():
        raise ValueError("Must be an IANA timezone, such as Europe/Berlin")
    return value


class ScheduleCreate(JobSpec):
    name: str = Field(pattern=NAME_PATTERN, examples=["daily-report"])
    cron: Annotated[str, AfterValidator(_check_cron)] = Field(
        max_length=100,
        examples=["30 9 * * MON-FRI"],
        description="Five fields: minute, hour, day of the month, month and weekday",
    )
    timezone: Annotated[str, AfterValidator(_check_timezone)] = Field(
        default="UTC", examples=["Europe/Berlin"], description="The IANA timezone the cron is in"
    )
    overlap: Overlap = Field(
        default=Overlap.SKIP,
        description="If a run is due while an earlier job of the schedule is unfinished: skip that "
        "run, or allow both",
    )


class ScheduleSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    cron: str
    timezone: str
    queue: str
    task: str
    timeout_seconds: int | None = Field(description="Null for the queue's setting")
    max_retries: int | None = Field(description="Null for the queue's setting")
    priority: int
    overlap: Overlap
    next_run_at: datetime | None = Field(description="Null while the schedule is paused")
    paused_at: datetime | None
    created_at: datetime


class ScheduleOut(ScheduleSummary):
    payload: Any


class ScheduleList(BaseModel):
    items: list[ScheduleSummary]


@router.post("", status_code=201, responses={409: {"model": ErrorBody}, 413: {"model": ErrorBody}})
def create_schedule(
    request: Request, application_id: CurrentApplication, actor: CurrentActor, body: ScheduleCreate
) -> ScheduleOut:
    with Session(request.app.state.engine) as session, session.begin():
        schedule = schedules.create_schedule(
            session,
            application_id,
            actor=actor,
            **body.model_dump(),
            limit=request.app.state.settings.max_schedules_per_application,
        )
        return ScheduleOut.model_validate(schedule)


@router.get("")
def list_schedules(request: Request, application_id: CurrentApplication) -> ScheduleList:
    """List schedules without their payloads."""
    with Session(request.app.state.engine) as session:
        found = schedules.list_schedules(session, application_id)
        return ScheduleList(items=[ScheduleSummary.model_validate(row) for row in found])


@router.get("/{name}")
def get_schedule(request: Request, application_id: CurrentApplication, name: Name) -> ScheduleOut:
    with Session(request.app.state.engine) as session:
        return ScheduleOut.model_validate(schedules.get_schedule(session, application_id, name))


@router.post("/{name}/pause")
def pause_schedule(
    request: Request, application_id: CurrentApplication, actor: CurrentActor, name: Name
) -> ScheduleOut:
    """Create no more jobs from this schedule. Those that exist still run."""
    with Session(request.app.state.engine) as session, session.begin():
        return ScheduleOut.model_validate(
            schedules.pause_schedule(session, application_id, name, actor=actor)
        )


@router.post("/{name}/resume")
def resume_schedule(
    request: Request, application_id: CurrentApplication, actor: CurrentActor, name: Name
) -> ScheduleOut:
    """Carry on from now. Runs missed while it was paused are not made up."""
    with Session(request.app.state.engine) as session, session.begin():
        return ScheduleOut.model_validate(
            schedules.resume_schedule(session, application_id, name, actor=actor)
        )


@router.delete("/{name}", status_code=204)
def delete_schedule(
    request: Request, application_id: CurrentApplication, actor: CurrentActor, name: Name
) -> None:
    """Delete the schedule, but not its jobs."""
    with Session(request.app.state.engine) as session, session.begin():
        schedules.delete_schedule(session, application_id, name, actor=actor)
