from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from taskflow.api.auth import CurrentApplication
from taskflow.api.errors import ErrorBody
from taskflow.services import queues

router = APIRouter(
    prefix="/queues",
    tags=["queues"],
    responses={401: {"model": ErrorBody}, 422: {"model": ErrorBody}},
)

# Safe to use in a URL without escaping.
NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,62}$"


class QueueCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME_PATTERN, examples=["emails"])
    default_timeout_seconds: int = Field(
        default=300, ge=1, le=3600, description="Used by jobs that do not set their own timeout"
    )
    max_retries: int = Field(
        default=5, ge=0, le=20, description="Used by jobs that do not set their own"
    )
    retry_initial_delay_seconds: int = Field(
        default=5, ge=1, le=3600, description="The longest wait before the first retry"
    )
    retry_multiplier: float = Field(
        default=2, ge=1, le=10, description="How much longer each further wait can be"
    )
    retry_max_delay_seconds: int = Field(
        default=900, ge=1, le=86400, description="No wait is longer than this"
    )


class QueueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    default_timeout_seconds: int
    max_retries: int
    retry_initial_delay_seconds: int
    retry_multiplier: float
    retry_max_delay_seconds: int
    paused_at: datetime | None = Field(description="While this is set, no job in the queue starts")
    created_at: datetime


class QueueList(BaseModel):
    items: list[QueueOut]


@router.post("", status_code=201, responses={409: {"model": ErrorBody}})
def create_queue(
    request: Request, application_id: CurrentApplication, body: QueueCreate
) -> QueueOut:
    # The block ends, and so commits, before the response is sent.
    with Session(request.app.state.engine) as session, session.begin():
        queue = queues.create_queue(
            session,
            application_id,
            **body.model_dump(),
            limit=request.app.state.settings.max_queues_per_application,
        )
        return QueueOut.model_validate(queue)


@router.get("")
def list_queues(request: Request, application_id: CurrentApplication) -> QueueList:
    with Session(request.app.state.engine) as session:
        found = queues.list_queues(session, application_id)
        return QueueList(items=[QueueOut.model_validate(queue) for queue in found])


@router.get("/{name}", responses={404: {"model": ErrorBody}})
def get_queue(
    request: Request,
    application_id: CurrentApplication,
    name: Annotated[str, Path(pattern=NAME_PATTERN)],
) -> QueueOut:
    with Session(request.app.state.engine) as session:
        return QueueOut.model_validate(queues.get_queue(session, application_id, name))


@router.post("/{name}/pause", responses={404: {"model": ErrorBody}})
def pause_queue(
    request: Request,
    application_id: CurrentApplication,
    name: Annotated[str, Path(pattern=NAME_PATTERN)],
) -> QueueOut:
    """Start no more jobs from this queue. Running ones carry on, and new ones are accepted."""
    with Session(request.app.state.engine) as session, session.begin():
        return QueueOut.model_validate(queues.pause_queue(session, application_id, name))


@router.post("/{name}/resume", responses={404: {"model": ErrorBody}})
def resume_queue(
    request: Request,
    application_id: CurrentApplication,
    name: Annotated[str, Path(pattern=NAME_PATTERN)],
) -> QueueOut:
    """Let jobs start again. Workers can take a few seconds to notice."""
    with Session(request.app.state.engine) as session, session.begin():
        queue = QueueOut.model_validate(queues.resume_queue(session, application_id, name))
    request.app.state.dispatcher.wake()  # after the commit, or it would still skip the queue
    return queue
