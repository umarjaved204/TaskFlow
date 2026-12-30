import logging
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from redis import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


class Readiness(BaseModel):
    status: Literal["ready", "degraded", "unavailable"]
    postgres: Literal["up", "down"]
    redis: Literal["up", "down"]


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """The process is alive. Checks no dependencies."""
    return {"status": "alive"}


@router.get("/readyz", responses={503: {"model": Readiness}})
def readyz(request: Request, response: Response) -> Readiness:
    """Postgres is required. Without Redis the API still accepts work, so it is only degraded."""
    found = check_services(request)
    if found.postgres == "down":
        response.status_code = 503
    return found


def check_services(request: Request) -> Readiness:
    postgres_up = redis_up = True
    try:
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        postgres_up = False
        logger.warning("Postgres is not reachable: %s", type(error).__name__)
    try:
        request.app.state.redis.ping()
    except RedisError as error:
        redis_up = False
        logger.warning("Redis is not reachable: %s", type(error).__name__)

    return Readiness(
        status="unavailable" if not postgres_up else "ready" if redis_up else "degraded",
        postgres="up" if postgres_up else "down",
        redis="up" if redis_up else "down",
    )
