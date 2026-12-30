from contextlib import suppress
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis import RedisError
from sqlalchemy.orm import Session

from taskflow.api.body_limit import MAX_BODY_BYTES
from taskflow.api.checked_route import CheckedRoute
from taskflow.broker.rate_limit import count_request
from taskflow.services.api_keys import Caller, authenticate

_bearer = HTTPBearer(auto_error=False, description="An application's API key")

# A 256 KB list costs the API about as much time as 12 small requests.
BYTES_PER_REQUEST = 16 * 1024


def _weight(request: Request) -> int:
    """How many requests this one counts as. Known before any of the body has been read."""
    # Without a length, any size can follow.
    unknown = "Transfer-Encoding" in request.headers
    size = MAX_BODY_BYTES if unknown else int(request.headers.get("Content-Length", 0))
    return 1 + min(size, MAX_BODY_BYTES) // BYTES_PER_REQUEST


def limit_requests(
    request: Request, caller: object, limit: int, message: str, weight: int = 1
) -> None:
    """Protects the API from clients that send too much. Without Redis, everything passes."""
    state = request.app.state
    if state.outage.active:
        state.dispatcher.wake()  # it finds out when Redis is back
        return
    wait = 0
    with suppress(RedisError), state.outage.watch():
        wait = count_request(state.redis, caller, limit, weight)
    if wait:
        raise HTTPException(429, message, headers={"Retry-After": str(wait)})


def _identify(request: Request, credentials: HTTPAuthorizationCredentials | None) -> Caller:
    if credentials is not None:
        with Session(request.app.state.engine) as session:
            caller = authenticate(session, credentials.credentials)
        if caller is not None:
            if limit := request.app.state.settings.rate_limit_per_minute:
                message = f"The application sent more than {limit} requests in this minute."
                weight = _weight(request)
                limit_requests(request, caller.application_id, limit, message, weight)
            return caller
    # One answer for every case, so a caller cannot tell a revoked key from an unknown one.
    raise HTTPException(401, "Invalid API key.", headers={"WWW-Authenticate": "Bearer"})


class KeyRoute(CheckedRoute):
    """Checks the key and counts the request before the body is read. Every /api/v1 router needs it:
    without it, no caller is known and each request fails."""

    @staticmethod
    async def check(request: Request) -> None:
        credentials = await _bearer(request)
        request.state.caller = await run_in_threadpool(_identify, request, credentials)


def _caller(request: Request, _: Annotated[object, Depends(_bearer)]) -> Caller:
    """What KeyRoute found out. The bearer scheme is only here for the API docs."""
    caller: Caller = request.state.caller
    return caller


def _current_application(caller: Annotated[Caller, Depends(_caller)]) -> UUID:
    return caller.application_id


def _current_actor(caller: Annotated[Caller, Depends(_caller)]) -> str:
    return caller.actor


# The only source of the application's identity. Never take it from the request itself.
CurrentApplication = Annotated[UUID, Depends(_current_application)]
# Who is asking, for the audit log. Both come from one look at the key.
CurrentActor = Annotated[str, Depends(_current_actor)]
