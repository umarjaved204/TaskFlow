import logging
from collections.abc import Callable
from hmac import compare_digest
from typing import Annotated, Any

from fastapi import Cookie, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from taskflow.api.auth import limit_requests
from taskflow.api.checked_route import CheckedRoute
from taskflow.db.models import AdminSession
from taskflow.services.admin_sessions import find_session

logger = logging.getLogger(__name__)

COOKIE = "taskflow_admin"

# Of one address, over all its demo sessions.
DEMO_REQUESTS_PER_MINUTE = 600
DEMO_ANALYTICS_PER_MINUTE = 10
_demo_endpoints: set[Callable[..., Any]] = set()


def demo_allowed[F: Callable[..., Any]](endpoint: F) -> F:
    """Marks what a demo visitor may do. Every admin route without this refuses them."""
    _demo_endpoints.add(endpoint)
    return endpoint


def _check_demo(request: Request) -> None:
    address = client_address(request)
    message = "Too many requests from this address in this minute."
    limit_requests(request, f"demo:{address}", DEMO_REQUESTS_PER_MINUTE, message)
    if request.scope["endpoint"] not in _demo_endpoints:
        raise HTTPException(403, "The demo is read-only and does not show this.")


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def check_origin(request: Request) -> None:
    """Refuse requests that a page of another site makes with the admin's browser."""
    if request.headers.get("Origin") not in request.app.state.admin_origins:
        raise HTTPException(403, "Requests from this origin are not allowed.")


def require_admin(
    request: Request,
    token: Annotated[str | None, Cookie(alias=COOKIE)] = None,
    csrf_token: Annotated[
        str | None,
        Header(alias="X-CSRF-Token", description="From the session; needed to change anything"),
    ] = None,
) -> AdminSession:
    """Every admin route but signing in goes through this. It never looks at API keys."""
    known: AdminSession | None = getattr(request.state, "admin", None)
    if known is not None:  # AdminRoute has already asked
        return known
    password = request.app.state.admin_password
    found = None
    if token is not None and password is not None:
        try:
            with Session(request.app.state.engine) as session:
                found = find_session(session, token, password)
        except OperationalError as error:
            logger.warning("A session could not be checked: %s", type(error).__name__)
            raise HTTPException(503, "Postgres is not reachable.") from error
    if found is None or (found.read_only and not request.app.state.settings.demo):
        raise HTTPException(401, "Sign in first.")
    if request.method not in ("GET", "HEAD"):
        check_origin(request)
        if not compare_digest((csrf_token or "").encode(), found.csrf_token.encode()):
            raise HTTPException(403, "The CSRF token is missing or wrong.")
    if found.read_only:
        _check_demo(request)
    return found


class AdminRoute(CheckedRoute):
    """Checks the session before the body is read. The dependency then only passes it on, and still
    protects a router that lacks this class."""

    @staticmethod
    async def check(request: Request) -> None:
        cookie, csrf_token = request.cookies.get(COOKIE), request.headers.get("X-CSRF-Token")
        request.state.admin = await run_in_threadpool(require_admin, request, cookie, csrf_token)


CurrentAdmin = Annotated[AdminSession, Depends(require_admin)]


def limit_demo_analytics(request: Request, admin: CurrentAdmin) -> None:
    """They read every attempt of the period, so they cost far more than other requests."""
    if admin.read_only:
        caller = f"demo-analytics:{client_address(request)}"
        message = "The demo limits how often analytics are worked out. Try again in a minute."
        limit_requests(request, caller, DEMO_ANALYTICS_PER_MINUTE, message)
