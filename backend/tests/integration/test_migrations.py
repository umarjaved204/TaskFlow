from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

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


def test_retries_migration_keeps_jobs_in_every_state(database_url: str) -> None:
    config = Config(Path(__file__).parents[2] / "alembic.ini")
    engine = create_engine(database_url)

    def jobs(columns: str) -> dict[str, tuple[Any, ...]]:
        with engine.connect() as connection:
            rows = connection.execute(text(f"SELECT task, {columns} FROM jobs"))  # noqa: S608
            return {row[0]: tuple(row[1:]) for row in rows}

    try:
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE applications, workers CASCADE"))
        command.downgrade(config, "0008")
        old = {
            # task: (status, error type of its attempt, or None for no attempt)
            "pending": ("pending", None),
            "queued": ("queued", None),
            "running": ("running", ""),
            "completed": ("completed", ""),
            "failed": ("failed", "ValueError"),
            "invalid": ("failed", "invalid_result"),
            "too_large": ("failed", "result_too_large"),
        }
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO applications (name) VALUES ('a')"))
            connection.execute(text("INSERT INTO workers (host) VALUES ('h')"))
            connection.execute(
                text(
                    "INSERT INTO queues (application_id, name, default_timeout_seconds)"
                    " SELECT id, 'q', 60 FROM applications"
                )
            )
            for task, (status, error_type) in old.items():
                connection.execute(
                    text(
                        "INSERT INTO jobs (application_id, queue_id, task, payload, status,"
                        " timeout_seconds, attempt) SELECT application_id, id, :task, '1', :status,"
                        " 60, :attempt FROM queues"
                    ),
                    {"task": task, "status": status, "attempt": int(error_type is not None)},
                )
                if error_type is not None:
                    connection.execute(
                        text(
                            "INSERT INTO job_attempts (job_id, attempt, worker_id, ready_at,"
                            " finished_at, error_type) SELECT j.id, 1, w.id, now(),"
                            " CASE WHEN j.status <> 'running' THEN now() END,"
                            " NULLIF(:error_type, '') FROM jobs j, workers w WHERE j.task = :task"
                        ),
                        {"task": task, "error_type": error_type},
                    )

        command.upgrade(config, "head")
        waiting, exhausted, permanent = (
            (5, 0, None),
            (0, 1, "retries_exhausted"),
            (0, 1, "non_retryable"),
        )
        assert jobs("status, max_retries, failure_count, failure_reason") == {
            "pending": ("pending", *waiting),
            "queued": ("queued", *waiting),
            "running": ("running", *waiting),
            "completed": ("completed", *waiting),
            "failed": ("failed", *exhausted),
            "invalid": ("failed", *permanent),
            "too_large": ("failed", *permanent),
        }
        # Priority 0 keeps the order that jobs had before there were priorities.
        same_place = "priority, score = EXTRACT(epoch FROM ready_at)::double precision"
        assert jobs(same_place) == dict.fromkeys(old, (0, True))
        outcome = "(SELECT outcome FROM job_attempts WHERE job_id = jobs.id)"
        assert jobs(outcome) == {
            **dict.fromkeys(("pending", "queued", "running"), (None,)),
            "completed": ("completed",),
            **dict.fromkeys(("failed", "invalid", "too_large"), ("failed",)),
        }

        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO jobs (application_id, queue_id, task, payload, status,"
                    " timeout_seconds, max_retries, failure_count)"
                    " SELECT application_id, id, 'retrying', '1', 'retrying', 60, 5, 1 FROM queues"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO job_attempts (job_id, attempt, worker_id, ready_at, outcome)"
                    " SELECT j.id, 1, w.id, now(), 'released' FROM jobs j, workers w"
                    " WHERE j.task = 'retrying'"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO jobs (application_id, queue_id, task, payload, status,"
                    " timeout_seconds, max_retries, cancel_requested_at)"
                    " SELECT application_id, id, 'cancelled', '1', 'cancelled', 60, 5, now()"
                    " FROM queues"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO job_attempts (job_id, attempt, worker_id, ready_at, outcome)"
                    " SELECT j.id, 1, w.id, now(), 'cancelled' FROM jobs j, workers w"
                    " WHERE j.task = 'cancelled'"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO jobs (application_id, queue_id, task, payload, status,"
                    " timeout_seconds, max_retries, ready_at)"
                    " SELECT application_id, id, 'scheduled', '1', 'scheduled', 60, 5,"
                    " now() + interval '1 day' FROM queues"
                )
            )
        command.downgrade(config, "0018")
        assert jobs("status, ready_at > now()")["scheduled"] == ("retrying", True)
        command.downgrade(config, "0013")
        assert jobs("status, failure_reason")["cancelled"] == ("failed", "non_retryable")
        assert jobs(outcome)["cancelled"] == ("failed",)
        command.downgrade(config, "0008")
        assert jobs("status") == {
            **{task: (status,) for task, (status, _) in old.items()},
            "retrying": ("pending",),
            "scheduled": ("pending",),
            "cancelled": ("failed",),
        }
        command.upgrade(config, "head")
        assert len(jobs("status")) == 10
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE applications, workers CASCADE"))
    finally:
        engine.dispose()
