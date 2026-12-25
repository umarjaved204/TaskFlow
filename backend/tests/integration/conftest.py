from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, make_url, text

from taskflow.config import Settings


@pytest.fixture(scope="session", autouse=True)
def database_url() -> Iterator[str]:
    """Point every integration test at a fresh, separate database."""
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
        yield url
