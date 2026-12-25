import io
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.orm import Session

from taskflow.api.app import create_app
from taskflow.config import Settings
from taskflow.connections import connect_redis
from taskflow.observability.logs import JsonFormatter
from taskflow.services.api_keys import create_key
from taskflow.services.applications import create_application


@pytest.fixture(scope="session", autouse=True)
def database_url() -> Iterator[str]:
    """Point every integration test at a fresh, separate, migrated database."""
    main = make_url(Settings().database_url.get_secret_value())
    test = main.set(database=f"{main.database}_test")
    admin = create_engine(main, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{test.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{test.database}"'))
    admin.dispose()
    url = test.render_as_string(hide_password=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TASKFLOW_DATABASE_URL", url)
        command.upgrade(Config(Path(__file__).parents[2] / "alembic.ini"), "head")
        yield url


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
def new_app(engine: Engine) -> Callable[[], dict[str, str]]:
    """A function that creates an application and returns the headers that authenticate it."""

    def create() -> dict[str, str]:
        name = f"app-{uuid4()}"
        with Session(engine) as session, session.begin():
            create_application(session, name, actor="test")
            key = create_key(session, name, "k", expires_at=None, actor="test")
        return {"Authorization": f"Bearer {key}"}

    return create
