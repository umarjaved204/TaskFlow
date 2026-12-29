import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from threading import Event, Thread

from anyio import to_thread
from fastapi import Depends, FastAPI

from taskflow.api import dashboard, errors, health
from taskflow.api.admin import applications, platform, resources
from taskflow.api.admin import session as admin_session
from taskflow.api.admin.auth import require_admin
from taskflow.api.body_limit import BodyLimitMiddleware
from taskflow.api.request_log import RequestLogMiddleware
from taskflow.api.v1 import jobs, queues, schedules
from taskflow.broker.outage import RedisOutage
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.domain.passwords import PasswordHash
from taskflow.engine.dispatch import dispatch_batch
from taskflow.engine.loop import Loop

logger = logging.getLogger(__name__)


def _admin_password(settings: Settings) -> PasswordHash | None:
    """A bad hash only turns sign-in off. Client apps must not lose the API over it."""
    text = settings.admin_password_hash.get_secret_value()
    if not text:
        return None
    try:
        return PasswordHash.parse(text)
    except ValueError:
        logger.error("TASKFLOW_ADMIN_PASSWORD_HASH is not a hash from hash-password")
        return None


def create_app() -> FastAPI:
    settings = Settings()
    engine = connect_postgres(settings, pool_size=settings.api_threads + 1)  # 1 for the dispatcher
    redis = connect_redis(settings)
    outage = RedisOutage()
    stopping = Event()

    def dispatch() -> int:
        while pause := outage.pause():
            if stopping.wait(pause):
                return 0
        with outage.watch():
            return dispatch_batch(engine, redis)

    dispatcher = Loop({"Dispatch": dispatch})

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Routes are plain `def`, so FastAPI runs them in this thread pool.
        to_thread.current_default_thread_limiter().total_tokens = settings.api_threads
        # Its own thread, so requests never wait for Redis. Daemon, so it can't block the exit.
        thread = Thread(target=dispatcher.run, name="dispatcher", daemon=True)
        thread.start()
        yield
        dispatcher.stop()
        stopping.set()
        await to_thread.run_sync(thread.join, 5)
        redis.close()
        engine.dispose()

    # FastAPI's own docs pages run scripts from a CDN. The dashboard's build has a /docs of its own.
    app = FastAPI(
        title="TaskFlow",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        # A redirect would go to whatever host the request names.
        redirect_slashes=False,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.redis = redis
    app.state.outage = outage
    app.state.dispatcher = dispatcher
    app.state.admin_password = _admin_password(settings)
    app.state.admin_origins = {o.strip() for o in settings.dashboard_origins.split(",")}
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RequestLogMiddleware)  # outermost, so it also logs refused bodies
    errors.install(app)
    app.include_router(health.router)
    app.include_router(queues.router, prefix="/api/v1")
    app.include_router(jobs.router, prefix="/api/v1")
    app.include_router(schedules.router, prefix="/api/v1")
    app.include_router(admin_session.sign_in_router, prefix="/api/admin/v1")
    # Admin routes go here, never next to the sign-in route: this is what protects them.
    for router in (admin_session.router, applications.router, resources.router, platform.router):
        app.include_router(router, prefix="/api/admin/v1", dependencies=[Depends(require_admin)])
    if settings.dashboard_dir:
        dashboard.install(app, settings.dashboard_dir)
    return app
