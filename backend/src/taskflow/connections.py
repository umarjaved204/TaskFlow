from typing import Any

import psycopg
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import Engine, create_engine, event

from taskflow.config import Settings

# A worker must find out quickly that Postgres is gone, while its leases still have time left. The
# scheduler must not get stuck on a dead connection, or nothing would be recovered.
_TIME_LIMITS = {
    "options": "-c statement_timeout=5000",
    # Drop a connection that is dead for 5 s. Windows ignores part of this.
    "tcp_user_timeout": 5000,
    "keepalives_idle": 2,
    "keepalives_interval": 1,
    "keepalives_count": 3,
}


def connect_postgres(settings: Settings, *, pool_size: int, time_limits: bool = False) -> Engine:
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_size=pool_size,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3, **(_TIME_LIMITS if time_limits else {})},
        hide_parameters=True,  # database errors are logged, and parameters include payloads
    )
    event.listen(engine, "handle_error", _leave_out_values)
    return engine


def _leave_out_values(context: Any) -> None:
    """Keep only the first line of a database error. The details can repeat a whole row, and these
    errors are logged."""
    error = context.original_exception
    if isinstance(error, psycopg.Error) and error.diag.message_primary:
        full, short = str(error), error.diag.message_primary
        error.args = (short,)
        if context.sqlalchemy_exception is not None:
            wrapped = context.sqlalchemy_exception
            wrapped.args = tuple(str(part).replace(full, short) for part in wrapped.args)


def connect_redis(settings: Settings, *, socket_timeout: float = 1) -> Redis:
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=1,
        socket_timeout=socket_timeout,
        # The default is 10 retries. Dispatch would hold its row locks through all of them.
        retry=Retry(NoBackoff(), 0),
    )
