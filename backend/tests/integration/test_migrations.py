from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from taskflow.db.models import Base


def table_names(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_migrations_run_both_ways_and_match_the_models(database_url: str) -> None:
    config = Config(Path(__file__).parents[2] / "alembic.ini")

    command.upgrade(config, "head")
    command.check(config)  # raises if the models and the migrated schema differ
    assert table_names(database_url) == {*Base.metadata.tables, "alembic_version"}

    command.downgrade(config, "base")
    assert table_names(database_url) == {"alembic_version"}

    command.upgrade(config, "head")
    assert table_names(database_url) == {*Base.metadata.tables, "alembic_version"}
