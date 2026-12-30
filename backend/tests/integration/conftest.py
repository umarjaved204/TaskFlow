import io
import logging
import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis import Redis
from sqlalchemy import URL, Connection, Engine, create_engine, insert, make_url, select, text
from sqlalchemy.orm import Session

from taskflow.api.app import create_app
from taskflow.config import Settings
from taskflow.connections import connect_postgres, connect_redis
from taskflow.db.models import Application, AuditRecord, Job, Queue, Worker
from taskflow.domain.states import JobStatus
from taskflow.observability.logs import JsonFormatter
from taskflow.services.api_keys import create_key
from taskflow.services.applications import create_application


@pytest.fixture(scope="session", autouse=True)
def database_url() -> Iterator[str]:
    """Point every integration test at a fresh, separate, migrated database.

    The code under test signs in as the API does. The URL returned is the superuser's, for preparing
    tests and looking at results.
    """
    main = make_url(Settings().database_url.get_secret_value())
    test = main.set(database=f"{main.database}_test")
    admin = create_engine(main, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{test.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{test.database}" OWNER taskflow_owner'))
        urls = {
            role: _add_login(connection, test, f"taskflow_{role}")
            for role in ("owner", "app", "worker")
        }
    admin.dispose()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("OWNER_DATABASE_URL", urls["owner"])
        patch.setenv("WORKER_DATABASE_URL", urls["worker"])
        patch.setenv("TASKFLOW_DATABASE_URL", urls["owner"])
        command.upgrade(Config(Path(__file__).parents[2] / "alembic.ini"), "head")
        patch.setenv("TASKFLOW_DATABASE_URL", urls["app"])
        yield test.render_as_string(hide_password=False)


def _add_login(connection: Connection, database: URL, role: str) -> str:
    """Return a URL that has exactly the rights of this role. The tests do not know its password, so
    they use a login of their own that always acts as the role."""
    name, password = f"{role}_test", secrets.token_hex(16)
    for statement in (
        f"DROP ROLE IF EXISTS {name}",
        f"CREATE ROLE {name} LOGIN PASSWORD '{password}' IN ROLE {role}",
        f"ALTER ROLE {name} SET role = '{role}'",
    ):
        connection.execute(text(statement))
    return database.set(username=name, password=password).render_as_string(hide_password=False)


@pytest.fixture
def as_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests that run migrations."""
    monkeypatch.setenv("TASKFLOW_DATABASE_URL", os.environ["OWNER_DATABASE_URL"])


@pytest.fixture
def worker_settings() -> Settings:
    """Sign in to Postgres as a worker does."""
    return Settings(database_url=SecretStr(os.environ["WORKER_DATABASE_URL"]))


@pytest.fixture
def worker_engine(worker_settings: Settings) -> Iterator[Engine]:
    """Has only the rights of a worker. Use it for everything that a worker does."""
    engine = connect_postgres(worker_settings, pool_size=20)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def redis_url() -> Iterator[None]:
    """Point every integration test at Redis database 1, emptied first. TaskFlow itself uses 0."""
    url = urlsplit(Settings().redis_url.get_secret_value())._replace(path="/1").geturl()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TASKFLOW_REDIS_URL", url)
        redis = connect_redis(Settings())
        redis.flushdb()
        redis.close()
        yield


@pytest.fixture
def redis() -> Iterator[Redis]:
    redis = connect_redis(Settings())
    yield redis
    redis.close()


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def output() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    # The test client logs its own request URLs in this process.
    handler.addFilter(lambda record: not record.name.startswith("httpx2"))
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    yield stream
    root.removeHandler(handler)
    root.setLevel(level)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


@pytest.fixture
def run_api(tmp_path: Path) -> Callable[..., AbstractContextManager[tuple[str, Path]]]:
    """A function that runs the API as a real server, and gives its URL and its log file."""

    @contextmanager
    def run(**env: str) -> Iterator[tuple[str, Path]]:
        port = env.get("TASKFLOW_API_PORT")
        if port is None:  # Linux refuses to probe a port that a server has just left
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = str(probe.getsockname()[1])
        base = f"http://127.0.0.1:{port}"
        log = tmp_path / "server.log"
        with log.open("wb") as stream:
            server = subprocess.Popen(
                [sys.executable, "-m", "taskflow.api"],
                env={**os.environ, "TASKFLOW_API_PORT": port, **env},
                stdout=stream,
                stderr=stream,
            )
            try:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        httpx2.get(f"{base}/healthz")
                        break
                    except httpx2.TransportError:
                        assert server.poll() is None, log.read_text()
                        assert time.monotonic() < deadline, log.read_text()
                        time.sleep(0.2)
                yield base, log
            finally:
                server.terminate()
                server.wait(timeout=10)

    return run


@pytest.fixture
def new_app(engine: Engine) -> Callable[[], dict[str, str]]:
    """A function that creates an application and returns the headers that authenticate it."""

    def create() -> dict[str, str]:
        name = f"app-{uuid4()}"
        with Session(engine) as session, session.begin():
            create_application(session, name, actor="test")
            key = create_key(session, name, "k", expires_at=None, actor="test")
        return {"Authorization": f"Bearer {key}"}

    return create


@pytest.fixture
def audit(engine: Engine) -> Callable[[dict[str, str]], list[tuple[str, str, Any]]]:
    """A function that returns what was recorded for the key in these headers, oldest first."""

    def read(headers: dict[str, str]) -> list[tuple[str, str, Any]]:
        prefix = headers["Authorization"].removeprefix("Bearer tf_")[:12]
        with engine.connect() as connection:
            rows = connection.execute(
                select(AuditRecord.action, AuditRecord.target, AuditRecord.settings)
                .where(AuditRecord.actor == f"api_key:{prefix}")
                .order_by(AuditRecord.id)
            )
            return [(row.action, row.target, row.settings) for row in rows]

    return read


@pytest.fixture
def audit_blocked(engine: Engine) -> Callable[[], AbstractContextManager[None]]:
    """A function that keeps Postgres from storing audit records inside its block."""

    @contextmanager
    def block() -> Iterator[None]:
        with engine.begin() as connection:
            connection.execute(
                text("ALTER TABLE audit_log ADD CONSTRAINT blocked CHECK (false) NOT VALID")
            )
        try:
            yield
        finally:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE audit_log DROP CONSTRAINT blocked"))

    return block


@pytest.fixture
def new_queue(engine: Engine) -> Callable[[], UUID]:
    """A function that creates a queue in an application of its own."""

    def create() -> UUID:
        with Session(engine) as session, session.begin():
            application = Application(name=f"app-{uuid4()}")
            session.add(application)
            session.flush()
            queue = Queue(
                application_id=application.id,
                name="q",
                default_timeout_seconds=60,
                max_retries=5,
                retry_initial_delay_seconds=5,
                retry_multiplier=2,
                retry_max_delay_seconds=900,
            )
            session.add(queue)
            session.flush()
            return queue.id

    return create


@pytest.fixture
def queue_id(new_queue: Callable[[], UUID]) -> UUID:
    return new_queue()


@pytest.fixture
def add_jobs() -> Callable[..., set[str]]:
    """A function that adds pending jobs, without retries, and returns their IDs."""

    def add(engine: Engine, queue_id: UUID, count: int = 1) -> set[str]:
        with engine.begin() as connection:
            application_id = connection.scalar(
                select(Queue.application_id).where(Queue.id == queue_id)
            )
            row: dict[str, object] = {
                "application_id": application_id,
                "queue_id": queue_id,
                "task": "t",
                "payload": {},
                "status": JobStatus.PENDING,
                "timeout_seconds": 60,
                "max_retries": 0,
            }
            ids = connection.scalars(insert(Job).values([row] * count).returning(Job.id))
            return {str(job_id) for job_id in ids}

    return add


@pytest.fixture
def worker_id(engine: Engine) -> UUID:
    with Session(engine) as session, session.begin():
        worker = Worker(host="test", slots=1)
        session.add(worker)
        session.flush()
        return worker.id
