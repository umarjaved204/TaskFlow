from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio import to_thread
from fastapi import FastAPI
from redis import Redis
from sqlalchemy import create_engine

from taskflow.api import errors, health
from taskflow.api.body_limit import BodyLimitMiddleware
from taskflow.api.request_log import RequestLogMiddleware
from taskflow.api.v1 import jobs, queues
from taskflow.config import Settings


def create_app() -> FastAPI:
    settings = Settings()
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.api_threads,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
        hide_parameters=True,  # database errors are logged, and parameters include payloads
    )
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(), socket_connect_timeout=1, socket_timeout=1
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Routes are plain `def`, so FastAPI runs them in this thread pool.
        to_thread.current_default_thread_limiter().total_tokens = settings.api_threads
        yield
        redis.close()
        engine.dispose()

    app = FastAPI(title="TaskFlow", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.redis = redis
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RequestLogMiddleware)  # outermost, so it also logs refused bodies
    errors.install(app)
    app.include_router(health.router)
    app.include_router(queues.router, prefix="/api/v1")
    app.include_router(jobs.router, prefix="/api/v1")
    return app
