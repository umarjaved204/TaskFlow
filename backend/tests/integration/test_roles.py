"""What each database role may do. The other tests show that it is enough."""

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import ProgrammingError

from taskflow.db.models import Base

WORKER_WRITES = {
    "queues": {"created_at"},  # only so that it can lock the row
    "jobs": {
        *("status", "attempt", "lease_expires_at", "result", "failure_count"),
        *("failure_reason", "ready_at", "finished_at"),
    },
    "job_attempts": {
        *("finished_at", "outcome", "retry_delay_seconds", "error_type", "error_message"),
    },
    "workers": {"last_seen_at", "stopping_at", "stopped_at"},
}


def test_no_role_of_ours_is_powerful(engine: Engine) -> None:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls,"
                " (SELECT count(*) FROM pg_auth_members WHERE member = r.oid)"
                " FROM pg_roles r WHERE rolname IN"
                " ('taskflow_owner', 'taskflow_app', 'taskflow_worker')"
            )
        ).all()
    assert [tuple(row) for row in rows] == [(False,) * 5 + (0,)] * 3


def test_the_app_role_can_use_every_table_and_a_worker_only_what_it_needs(engine: Engine) -> None:
    """Fails for a new table until a migration has decided who may use it."""
    tables = set(Base.metadata.tables)

    def granted(role: str, right: str) -> set[str]:
        with engine.connect() as connection:
            return {
                table
                for table in tables
                if connection.scalar(
                    text("SELECT has_table_privilege(:role, :table, :right)"),
                    {"role": role, "table": table, "right": right},
                )
            }

    for right in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        assert granted("taskflow_app", right) == tables
    assert granted("taskflow_worker", "SELECT") == {
        *("applications", "queues", "jobs", "job_attempts", "workers"),
    }
    assert granted("taskflow_worker", "INSERT") == {"job_attempts", "workers"}
    for right in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):  # of whole tables
        assert granted("taskflow_worker", right) == set()
    with engine.connect() as connection:
        for table in tables:
            writes = {
                column["name"]
                for column in inspect(connection).get_columns(table)
                if connection.scalar(
                    text("SELECT has_column_privilege('taskflow_worker', :t, :c, 'UPDATE')"),
                    {"t": table, "c": column["name"]},
                )
            }
            assert writes == WORKER_WRITES.get(table, set()), table


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM api_keys",
        "SELECT * FROM admin_sessions",
        "INSERT INTO admin_sessions DEFAULT VALUES",
        "UPDATE audit_log SET actor = 'x'",
        "DELETE FROM audit_log",
        "DELETE FROM jobs",
        "UPDATE jobs SET payload = '1'",
        "UPDATE applications SET disabled_at = NULL",
        "CREATE TABLE mine (x int)",
        "COPY (SELECT 1) TO PROGRAM 'id'",
        "SELECT pg_read_file('/etc/passwd')",
        "SET ROLE taskflow_app",
    ],
)
def test_a_worker_is_refused(worker_engine: Engine, statement: str) -> None:
    with worker_engine.connect() as connection, pytest.raises(ProgrammingError, match="permission"):
        connection.execute(text(statement))
