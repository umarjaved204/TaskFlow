from contextlib import suppress
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis import RedisError
from sqlalchemy.orm import Session

from taskflow.broker.rate_limit import count_request
from taskflow.services.api_keys import Caller, authenticate

_bearer = HTTPBearer(auto_error=False, description="An application's API key")


def _limit_requests(request: Request, application_id: UUID) -> None:
    """Protects the API from clients that send too much. Without Redis, everything passes."""
    state = request.app.state
    limit = state.settings.rate_limit_per_minute
    if not limit:
        return
    if state.outage.active:
        state.dispatcher.wake()  # it finds out when Redis is back
        return
    wait = 0
    with suppress(RedisError), state.outage.watch():
        wait = count_request(state.redis, application_id, limit)
    if wait:
        message = f"The application sent more than {limit} requests in this minute."
        raise HTTPException(429, message, headers={"Retry-After": str(wait)})


def _caller(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Caller:
    if credentials is not None:
        with Session(request.app.state.engine) as session:
            caller = authenticate(session, credentials.credentials)
        if caller is not None:
            _limit_requests(request, caller.application_id)
            return caller
    # One answer for every case, so a caller cannot tell a revoked key from an unknown one.
    raise HTTPException(401, "Invalid API key.", headers={"WWW-Authenticate": "Bearer"})


def _current_application(caller: Annotated[Caller, Depends(_caller)]) -> UUID:
    return caller.application_id


def _current_actor(caller: Annotated[Caller, Depends(_caller)]) -> str:
    return caller.actor


# The only source of the application's identity. Never take it from the request itself.
CurrentApplication = Annotated[UUID, Depends(_current_application)]
# Who is asking, for the audit log. Both come from one look at the key.
CurrentActor = Annotated[str, Depends(_current_actor)]
