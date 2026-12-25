import io
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text

from taskflow.config import Settings
from taskflow.observability.logs import JsonFormatter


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
