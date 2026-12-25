from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import Engine, create_engine

from taskflow.config import Settings


def connect_postgres(settings: Settings, *, pool_size: int) -> Engine:
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_size=pool_size,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
        hide_parameters=True,  # database errors are logged, and parameters include payloads
    )


def connect_redis(settings: Settings, *, socket_timeout: float = 1) -> Redis:
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=1,
        socket_timeout=socket_timeout,
        # The default is 10 retries. Dispatch would hold its row locks through all of them.
        retry=Retry(NoBackoff(), 0),
    )
