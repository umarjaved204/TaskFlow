import logging
from datetime import datetime
from threading import Lock

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.orm import Session

from taskflow.api.admin.applications import ACTOR
from taskflow.api.admin.auth import COOKIE, AdminRoute, CurrentAdmin, check_origin
from taskflow.api.checked_route import CheckedRoute
from taskflow.api.errors import ErrorBody
from taskflow.services import admin_sessions, audit, login_throttle

logger = logging.getLogger(__name__)


class SignInRoute(CheckedRoute):
    """Checks the origin first, so that other sites cannot use up the attempts."""

    @staticmethod
    async def check(request: Request) -> None:
        check_origin(request)


# Apart from the rest, because it is the only admin route that works without a session.
sign_in_router = APIRouter(prefix="/session", tags=["admin"], route_class=SignInRoute)
router = APIRouter(
    prefix="/session", tags=["admin"], route_class=AdminRoute, responses={401: {"model": ErrorBody}}
)

COOKIE_PATH = "/api/admin"

# Each check takes 32 MB and a good part of a second.
_checking = Lock()


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: SecretStr = Field(max_length=1024)


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    csrf_token: str = Field(description="Send as X-CSRF-Token with every request but GET")
    expires_at: datetime


@sign_in_router.post(
    "",
    status_code=201,
    responses={status: {"model": ErrorBody} for status in (401, 403, 422, 429, 503)},
)
def sign_in(request: Request, response: Response, body: SignIn) -> SessionOut:
    """Sign in as the admin. The session is in an HttpOnly cookie."""
    password = request.app.state.admin_password
    if password is None:
        raise HTTPException(
            503, "Sign-in is off. Set TASKFLOW_ADMIN_PASSWORD_HASH to a hash from hash-password."
        )
    address = request.client.host if request.client else "unknown"
    engine = request.app.state.engine
    with Session(engine) as session, session.begin():
        login_throttle.count_attempt(session, address)
    if not _checking.acquire(blocking=False):  # waiting would take up the API's threads
        raise HTTPException(429, "Another sign-in is being checked. Try again.")
    try:
        matches = password.matches(body.password.get_secret_value())
    finally:
        _checking.release()
    if not matches:
        logger.warning("Wrong admin password", extra={"fields": {"address": address}})
        raise HTTPException(401, "Wrong password.")
    with Session(engine) as session, session.begin():
        login_throttle.clear_attempts(session, address)
        token, started = admin_sessions.start_session(session, password)
        audit.record(
            session, None, actor=ACTOR, action="admin.sign_in", target=f"address:{address}"
        )
        result = SessionOut.model_validate(started)
    logger.info("Admin signed in", extra={"fields": {"address": address}})
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(admin_sessions.LIFETIME.total_seconds()),
        path=COOKIE_PATH,
        secure=True,  # browsers make an exception for http://localhost
        httponly=True,
        samesite="strict",
    )
    return result


@router.get("")
def get_session(admin: CurrentAdmin) -> SessionOut:
    return SessionOut.model_validate(admin)


@router.delete("", status_code=204, responses={403: {"model": ErrorBody}})
def sign_out(request: Request, response: Response, admin: CurrentAdmin) -> None:
    with Session(request.app.state.engine) as session, session.begin():
        admin_sessions.end_session(session, admin.token_hash)
    response.delete_cookie(COOKIE, path=COOKIE_PATH, secure=True, httponly=True, samesite="strict")
