from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from taskflow.api.admin.auth import AdminRoute, demo_allowed
from taskflow.api.admin.paging import Limit, Page, to_page
from taskflow.api.errors import ErrorBody
from taskflow.db.models import Application
from taskflow.domain.names import clean_application_name, clean_name
from taskflow.services import api_keys, applications

ACTOR = "admin"

router = APIRouter(
    prefix="/applications",
    tags=["admin"],
    route_class=AdminRoute,
    responses={status: {"model": ErrorBody} for status in (401, 403, 404, 422)},
)


def _application(request: Request, application_id: UUID) -> Application:
    with Session(request.app.state.engine) as session:
        return applications.get_application(session, application_id)


# From the address. Only admin routes may do this: in /api/v1 it comes from the key.
ChosenApplication = Annotated[Application, Depends(_application)]
Name = Annotated[str, AfterValidator(clean_name)]
Prefix = Annotated[str, Path(pattern=r"^[0-9a-f]{12}$")]


class ApplicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, AfterValidator(clean_application_name)]


class ApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    created_at: datetime
    disabled_at: datetime | None = Field(
        description="While this is set, its keys are refused and none of its jobs start"
    )


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    expires_in_days: int | None = Field(
        default=None, ge=1, le=3650, description="Null for a key that never expires"
    )


class NewKeyOut(BaseModel):
    key: str = Field(description="The full key. No later answer contains it")


class KeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    prefix: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None


@router.post("", status_code=201, responses={409: {"model": ErrorBody}})
def create_application(request: Request, body: ApplicationCreate) -> ApplicationOut:
    with Session(request.app.state.engine) as session, session.begin():
        return ApplicationOut.model_validate(
            applications.create_application(session, body.name, actor=ACTOR)
        )


@router.get("")
@demo_allowed
def list_applications(
    request: Request, cursor: UUID | None = None, limit: Limit = 50
) -> Page[ApplicationOut]:
    with Session(request.app.state.engine) as session:
        found = applications.list_applications(session, before=cursor, limit=limit + 1)
        return to_page(ApplicationOut, found, limit)


@router.get("/{application_id}")
@demo_allowed
def get_application(application: ChosenApplication) -> ApplicationOut:
    return ApplicationOut.model_validate(application)


@router.post("/{application_id}/disable")
def disable_application(request: Request, application: ChosenApplication) -> ApplicationOut:
    """Refuse its keys, start none of its jobs and fire none of its schedules. Running jobs finish.

    Repeating this is harmless.
    """
    with Session(request.app.state.engine) as session, session.begin():
        applications.disable_application(session, application.id, actor=ACTOR)
        return ApplicationOut.model_validate(applications.get_application(session, application.id))


@router.post("/{application_id}/enable")
def enable_application(request: Request, application: ChosenApplication) -> ApplicationOut:
    """Let it carry on. Workers can take a few seconds to notice."""
    with Session(request.app.state.engine) as session, session.begin():
        applications.enable_application(session, application.id, actor=ACTOR)
        enabled = ApplicationOut.model_validate(
            applications.get_application(session, application.id)
        )
    request.app.state.dispatcher.wake()  # after the commit, or it would still skip its queues
    return enabled


@router.post("/{application_id}/keys", status_code=201)
def create_key(request: Request, application: ChosenApplication, body: KeyCreate) -> NewKeyOut:
    days = body.expires_in_days
    expires_at = datetime.now(UTC) + timedelta(days=days) if days else None
    with Session(request.app.state.engine) as session, session.begin():
        key = api_keys.create_key(
            session, application.name, body.name, expires_at=expires_at, actor=ACTOR
        )
    return NewKeyOut(key=key)


@router.get("/{application_id}/keys")
def list_keys(
    request: Request, application: ChosenApplication, cursor: UUID | None = None, limit: Limit = 50
) -> Page[KeyOut]:
    with Session(request.app.state.engine) as session:
        found = api_keys.list_keys(session, application.name, before=cursor, limit=limit + 1)
        return to_page(KeyOut, found, limit)


@router.post("/{application_id}/keys/{prefix}/revoke", status_code=204)
def revoke_key(request: Request, application: ChosenApplication, prefix: Prefix) -> None:
    """Stop the key from working, permanently."""
    with Session(request.app.state.engine) as session, session.begin():
        api_keys.revoke_key(session, prefix, actor=ACTOR, application_id=application.id)
