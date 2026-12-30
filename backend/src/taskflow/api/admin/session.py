import logging
from datetime import datetime, timedelta
from threading import Lock

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.orm import Session

from taskflow.api.admin.applications import ACTOR
from taskflow.api.admin.auth import (
    COOKIE,
    AdminRoute,
    CurrentAdmin,
    check_origin,
    client_address,
    demo_allowed,
)
from taskflow.api.checked_route import CheckedRoute
from taskflow.api.errors import ErrorBody
from taskflow.domain.passwords import PasswordHash
from taskflow.services import admin_sessions, audit, login_throttle

logger = logging.getLogger(__name__)


class SignInRoute(CheckedRoute):
    """Checks the origin first, so that other sites cannot use up the attempts."""

    @staticmethod
    async def check(request: Request) -> None:
        if request.method != "GET":  # browsers then send no origin
            check_origin(request)


# Apart from the rest, because these are the only admin routes that work without a session.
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
    read_only: bool = Field(description="It belongs to a demo visitor, who can change nothing")


def _password(request: Request) -> PasswordHash:
    password: PasswordHash | None = request.app.state.admin_password
    if password is None:
        raise HTTPException(
            503, "Sign-in is off. Set TASKFLOW_ADMIN_PASSWORD_HASH to a hash from hash-password."
        )
    return password


def _set_cookie(response: Response, token: str, lifetime: timedelta) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(lifetime.total_seconds()),
        path=COOKIE_PATH,
        secure=True,  # browsers make an exception for http://localhost
        httponly=True,
        samesite="strict",
    )


@sign_in_router.post(
    "",
    status_code=201,
    responses={status: {"model": ErrorBody} for status in (401, 403, 422, 429, 503)},
)
def sign_in(request: Request, response: Response, body: SignIn) -> SessionOut:
    """Sign in as the admin. The session is in an HttpOnly cookie."""
    password = _password(request)
    address = client_address(request)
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
    _set_cookie(response, token, admin_sessions.LIFETIME)
    return result


class DemoOut(BaseModel):
    available: bool


@sign_in_router.get("/demo")
def get_demo(request: Request) -> DemoOut:
    """Whether a demo can be started. For the sign-in page, so it needs no session."""
    state = request.app.state
    return DemoOut(available=state.settings.demo and state.admin_password is not None)


@sign_in_router.post(
    "/demo",
    status_code=201,
    responses={status: {"model": ErrorBody} for status in (403, 404, 429, 503)},
)
def start_demo(request: Request, response: Response) -> SessionOut:
    """Look around without a password, if TASKFLOW_DEMO is on. The session can change nothing."""
    if not request.app.state.settings.demo:
        raise HTTPException(404, "There is no demo here.")
    password = _password(request)
    with Session(request.app.state.engine) as session, session.begin():
        login_throttle.count_demo(session, client_address(request))
        # Not in the audit log, which strangers could fill this way.
        token, started = admin_sessions.start_session(session, password, read_only=True)
        result = SessionOut.model_validate(started)
    _set_cookie(response, token, admin_sessions.DEMO_LIFETIME)
    return result


@router.get("")
@demo_allowed
def get_session(admin: CurrentAdmin) -> SessionOut:
    return SessionOut.model_validate(admin)


@router.delete("", status_code=204, responses={403: {"model": ErrorBody}})
@demo_allowed
def sign_out(request: Request, response: Response, admin: CurrentAdmin) -> None:
    with Session(request.app.state.engine) as session, session.begin():
        admin_sessions.end_session(session, admin.token_hash)
    response.delete_cookie(COOKIE, path=COOKIE_PATH, secure=True, httponly=True, samesite="strict")
