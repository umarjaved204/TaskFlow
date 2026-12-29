import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
)
from sqlalchemy.orm import Session

from taskflow.api.auth import CurrentActor, CurrentApplication, KeyRoute
from taskflow.api.errors import ErrorBody
from taskflow.domain.json_values import check_json
from taskflow.domain.names import NAME_PATTERN
from taskflow.domain.states import AttemptOutcome, FailureReason, JobStatus
from taskflow.services import jobs

router = APIRouter(
    prefix="/jobs",
    route_class=KeyRoute,
    tags=["jobs"],
    responses={status: {"model": ErrorBody} for status in (401, 404, 422, 429)},
)


def _storable(value: object) -> object:
    check_json(value)
    return value


MAX_DELAY = timedelta(days=365)


def _written_as_a_date(value: object) -> object:
    """Pydantic would read 600 as ten minutes after 1970, so the job would run at once."""
    if not isinstance(value, str) or not re.match(r"\d{4}-", value):
        raise ValueError("Must be a date and time with a UTC offset, such as 2027-01-31T09:00:00Z")
    return value


def _within_a_year(value: datetime) -> datetime:
    """Returns it in UTC, so that one moment has one idempotency hash, whatever its offset."""
    try:
        value = value.astimezone(UTC)
    except OverflowError:  # at the very ends of the calendar
        raise ValueError("Out of range") from None
    if value > datetime.now(UTC) + MAX_DELAY:
        raise ValueError(f"Must be at most {MAX_DELAY.days} days ahead")
    return value


RunAt = Annotated[
    AwareDatetime, BeforeValidator(_written_as_a_date), AfterValidator(_within_a_year)
]


class JobSpec(BaseModel):
    """What to run, and how. Submitted jobs and schedules have this in common."""

    model_config = ConfigDict(extra="forbid")

    queue: str = Field(pattern=NAME_PATTERN, examples=["emails"])
    task: str = Field(
        pattern=r"^[A-Za-z0-9_.:-]{1,200}$",
        examples=["send_email"],
        description="The name the worker registered its handler under",
    )
    payload: Annotated[Any, AfterValidator(_storable)] = Field(
        default=None, description="Any JSON value, up to 256 KB", examples=[{"to": "a@example.com"}]
    )
    timeout_seconds: int | None = Field(
        default=None, ge=1, le=3600, description="Defaults to the queue's setting"
    )
    max_retries: int | None = Field(
        default=None, ge=0, le=20, description="Defaults to the queue's setting"
    )
    priority: int = Field(
        default=0,
        ge=0,
        le=9,
        description="Each level lets the job overtake jobs of its queue that have waited up to "
        "60 seconds longer",
    )


class JobSubmit(JobSpec):
    run_at: RunAt | None = Field(
        default=None,
        description="Do not start the job before this time. It needs a UTC offset and can be up "
        "to 365 days ahead. A time in the past means now",
        examples=["2027-01-31T09:00:00+01:00"],
    )


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    queue: str
    task: str
    status: JobStatus
    priority: int
    timeout_seconds: int
    max_retries: int
    failure_count: int = Field(description="The job is retried until this passes max_retries")
    failure_reason: FailureReason | None = Field(
        description="Why a failed job is not retried; null for any other job"
    )
    cancel_requested_at: datetime | None = Field(
        description="A running job stops within seconds of this, unless it completes first"
    )
    schedule: str | None = Field(
        description="The schedule that created the job; null if a client did, or if it was deleted"
    )
    scheduled_for: datetime | None = Field(
        description="The run time of the schedule that this job is for"
    )
    ready_at: datetime = Field(
        description="When the job could start, or can: its run_at, or when its retry is due"
    )
    created_at: datetime


class JobOut(JobSummary):
    payload: Any
    result: Any = Field(description="What the handler returned; null until the job completes")
    error_type: str | None = Field(
        description="From the latest attempt. Also set while a failed job waits to run again"
    )
    error_message: str | None


class AttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attempt: int
    ready_at: datetime
    started_at: datetime
    finished_at: datetime | None
    outcome: AttemptOutcome | None = Field(description="Null until the attempt has finished")
    retry_delay_seconds: float | None = Field(
        description="How long the job waits before its next attempt; null if it is not retried"
    )
    error_type: str | None = Field(description="Null if the attempt succeeded or has not finished")
    error_message: str | None


class AttemptList(BaseModel):
    items: list[AttemptOut]


class JobPage(BaseModel):
    items: list[JobSummary]
    next_cursor: UUID | None = Field(description="Pass as cursor to get the next, older page")


def _hash(body: JobSubmit) -> bytes:
    """The same for two bodies that mean the same.

    Fields at their default are left out, so adding an optional field does not change old hashes.
    """
    return hashlib.sha256(
        json.dumps(
            body.model_dump(exclude_defaults=True), sort_keys=True, default=datetime.isoformat
        ).encode()
    ).digest()


@router.post(
    "",
    status_code=201,
    responses={
        200: {"model": JobOut, "description": "The job this idempotency key already created"},
        409: {"model": ErrorBody, "description": "The application has too many unfinished jobs"},
        413: {"model": ErrorBody},
    },
)
def submit_job(
    request: Request,
    response: Response,
    application_id: CurrentApplication,
    body: JobSubmit,
    idempotency_key: Annotated[
        str | None,
        Header(
            pattern=r"^[ -~]{1,255}$",
            description="Makes it safe to send the request again: the same key and body return "
            "the job that already exists. 1 to 255 printable ASCII characters",
        ),
    ] = None,
) -> JobOut:
    with Session(request.app.state.engine) as session, session.begin():
        row, created = jobs.submit_job(
            session,
            application_id,
            queue=body.queue,
            task=body.task,
            payload=body.payload,
            timeout_seconds=body.timeout_seconds,
            max_retries=body.max_retries,
            priority=body.priority,
            run_at=body.run_at,
            idempotency_key=idempotency_key,
            request_hash=_hash(body) if idempotency_key is not None else None,
            max_unfinished=request.app.state.settings.max_unfinished_jobs_per_application,
        )
        job = JobOut.model_validate(row)
    if not created:
        response.status_code = 200
    request.app.state.dispatcher.wake()  # after the commit, or it would not see the job
    return job


@router.get("")
def list_jobs(
    request: Request,
    application_id: CurrentApplication,
    queue: Annotated[str | None, Query(pattern=NAME_PATTERN)] = None,
    status: JobStatus | None = None,
    cursor: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> JobPage:
    """List jobs, newest first, without their payloads and results."""
    with Session(request.app.state.engine) as session:
        # One extra row shows whether there is another page.
        found = jobs.list_jobs(
            session, application_id, queue=queue, status=status, before=cursor, limit=limit + 1
        )
    items = [JobSummary.model_validate(job) for job in found[:limit]]
    return JobPage(items=items, next_cursor=items[-1].id if len(found) > limit else None)


@router.get("/{job_id}")
def get_job(request: Request, application_id: CurrentApplication, job_id: UUID) -> JobOut:
    with Session(request.app.state.engine) as session:
        return JobOut.model_validate(jobs.get_job(session, application_id, job_id))


@router.get("/{job_id}/attempts")
def list_attempts(
    request: Request, application_id: CurrentApplication, job_id: UUID
) -> AttemptList:
    """List every time a worker ran the job, oldest first."""
    with Session(request.app.state.engine) as session:
        found = jobs.list_attempts(session, application_id, job_id)
        return AttemptList(items=[AttemptOut.model_validate(attempt) for attempt in found])


@router.post(
    "/{job_id}/cancel",
    responses={
        202: {"model": JobOut, "description": "The job is running, and its worker will stop it"},
        409: {"model": ErrorBody, "description": "The job has already completed or failed"},
    },
)
def cancel_job(
    request: Request,
    response: Response,
    application_id: CurrentApplication,
    actor: CurrentActor,
    job_id: UUID,
) -> JobOut:
    """Cancel a job. One that is waiting will never run. Repeating this is harmless."""
    with Session(request.app.state.engine) as session, session.begin():
        job = JobOut.model_validate(jobs.cancel_job(session, application_id, job_id, actor=actor))
    if job.status is JobStatus.RUNNING:
        response.status_code = 202
    return job


@router.post(
    "/{job_id}/retry",
    responses={409: {"model": ErrorBody, "description": "The job has not failed"}},
)
def retry_job(
    request: Request, application_id: CurrentApplication, actor: CurrentActor, job_id: UUID
) -> JobOut:
    """Run a failed job again, with all of its retries."""
    with Session(request.app.state.engine) as session, session.begin():
        job = JobOut.model_validate(jobs.retry_job(session, application_id, job_id, actor=actor))
    request.app.state.dispatcher.wake()  # after the commit, or it would not see the job
    return job
