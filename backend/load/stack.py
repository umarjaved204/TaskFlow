"""A stack of its own for load tests, removed at the end with all its data."""

import os
import secrets
import subprocess
import time
from pathlib import Path
from types import TracebackType
from typing import Any, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).parents[2]
# Fixed, and part of every command, so that nothing here can reach the normal stack.
PROJECT = "taskflow-load"
COMPOSE = (
    *("docker", "compose", "--project-name", PROJECT),
    *("--file", str(ROOT / "docker-compose.yml")),
    *("--file", str(ROOT / "backend" / "load" / "compose.yml")),
)


class LoadTestError(Exception):
    """The test could not run, or a job did not end as it should."""


def run(*command: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, encoding="utf-8")
    if done.returncode != 0:
        raise LoadTestError(f"{' '.join(command)} failed:\n{done.stderr}")
    return done.stdout.strip()


class Stack:
    """Starts everything but workers, with one application and its queues."""

    def __init__(self, queues: dict[str, dict[str, object]], history: int = 0) -> None:
        """Each queue has a name and the settings to create it with.

        The history is how many finished jobs there are from the start, too young to be deleted.
        """
        self._password = secrets.token_hex(16)
        self._env = {
            **os.environ,
            "COMPOSE_DISABLE_ENV_FILE": "1",  # so that .env does not change the results
            "POSTGRES_PASSWORD": self._password,
            **{
                f"POSTGRES_{role}_PASSWORD": secrets.token_hex(16)
                for role in ("OWNER", "APP", "WORKER")
            },
            "REDIS_PASSWORD": self._password,
        }
        self._queues = queues
        self._history = history
        # Job IDs grow with time, so the jobs of the current run are those above this one.
        self.since = UUID(int=0)

    def compose(self, *args: str) -> str:
        return run(*COMPOSE, *args, env=self._env)

    def __enter__(self) -> Self:
        if self.compose("ps", "--all", "--quiet"):
            raise LoadTestError(
                "Another load test is running, or one was killed. To remove what it left:\n"
                f"docker compose --project-name {PROJECT} down --volumes"
            )
        try:
            self._start()
        except BaseException:
            self._remove()
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._remove()

    def _remove(self) -> None:
        self.compose("down", "--volumes", "--remove-orphans", "--timeout", "5")

    def _start(self) -> None:
        self.compose("build", "api")  # one image for all of them
        self.compose("up", "--detach", "--wait", "--scale", "worker=0")
        self.api = f"http://{self.compose('port', 'api', '8000')}/api/v1"
        host, port = self.compose("port", "postgres", "5432").split(":")
        self._database = make_conninfo(
            host=host, port=port, user="taskflow", dbname="taskflow", password=self._password
        )
        admin = ("exec", "-T", "api", "python", "-m", "taskflow.admin")
        self.compose(*admin, "create-app", "load")
        key = self.compose(*admin, "create-key", "load", "load")
        self.headers = {"Authorization": f"Bearer {key}"}
        with self.connect() as connection:
            for name, settings in self._queues.items():
                connection.execute(
                    """
                    INSERT INTO queues (application_id, name, concurrency_limit,
                        default_timeout_seconds, max_retries, retry_initial_delay_seconds,
                        retry_multiplier, retry_max_delay_seconds)
                    SELECT id, %s, %s, 60, 0, 1, 1, 1 FROM applications
                    """,
                    (name, settings.get("concurrency_limit")),
                )
        if self._history:
            self.add_history(self._history, oldest=29, newest=1)

    def connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self._database, autocommit=True)

    def query(self, sql: LiteralString, *values: object) -> list[tuple[Any, ...]]:
        with self.connect() as connection:
            return connection.execute(sql, values).fetchall()

    def start_run(self) -> None:
        """Count only the jobs from now on."""
        [(self.since,)] = self.query("SELECT uuidv7()")

    def clear(self) -> None:
        """Remove all jobs but the history, so that runs start alike. No job may be running."""
        with self.connect() as connection:
            connection.execute("DELETE FROM job_attempts WHERE job_id > %s", (self.since,))
            connection.execute("DELETE FROM jobs WHERE id > %s", (self.since,))
            connection.execute("VACUUM (INDEX_CLEANUP ON) jobs, job_attempts")
        self.compose("exec", "-T", "redis", "redis-cli", "FLUSHDB")

    def add_history(self, count: int, *, oldest: int, newest: int) -> None:
        """Completed jobs with one attempt each, which finished evenly between these days ago."""
        with self.connect() as connection:
            with connection.transaction():
                [(worker,)] = connection.execute(
                    "INSERT INTO workers (host, slots, stopped_at) VALUES ('old', 4, now())"
                    " RETURNING id"
                ).fetchall()
                connection.execute(
                    """
                    WITH old AS (
                        INSERT INTO jobs (id, application_id, queue_id, task, payload, status,
                            timeout_seconds, max_retries, attempt, result, created_at, ready_at,
                            finished_at)
                        SELECT uuidv7(-age), q.application_id, q.id, 'hello', '{"name": "Ada"}',
                            'completed', 60, 0, 1, '{"greeting": "Hello, Ada!"}', now() - age,
                            now() - age, now() - age + interval '0.1 s'
                        FROM (
                            SELECT n, make_interval(
                                secs => 86400 * (%s - (%s - %s) * n::float / %s)) AS age
                            FROM generate_series(1, %s) n
                        ) ages
                        JOIN queues q ON q.name = (%s::text[])[1 + n %% %s]
                        RETURNING id, ready_at, finished_at
                    )
                    INSERT INTO job_attempts (job_id, attempt, worker_id, ready_at, started_at,
                        finished_at, outcome)
                    SELECT id, 1, %s, ready_at, ready_at, finished_at, 'completed' FROM old
                    """,
                    (
                        *(oldest, oldest, newest, count, count),
                        *(list(self._queues), len(self._queues), worker),
                    ),
                )
            # Or Postgres would do both during the measurements.
            connection.execute("VACUUM (ANALYZE) jobs, job_attempts")
            connection.execute("CHECKPOINT")
        self.start_run()

    def history(self) -> tuple[int, int]:
        """How many finished jobs from before this run should stay, and how many should go."""
        [(young, old)] = self.query(
            """
            SELECT count(*) FILTER (WHERE finished_at >= now() - interval '30 days'),
                count(*) FILTER (WHERE finished_at < now() - interval '30 days')
            FROM jobs WHERE id <= %s
            """,
            self.since,
        )
        return young, old

    def add_jobs(self, count: int, queues: list[str], task: str, payload: str) -> None:
        """Straight into Postgres, all at once, so that the API does not slow down the workers."""
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs (application_id, queue_id, task, payload, status,
                    timeout_seconds, max_retries)
                SELECT q.application_id, q.id, %s, %s::jsonb, 'pending', 60, 0
                FROM generate_series(1, %s) n
                JOIN queues q ON q.name = (%s::text[])[1 + n %% %s]
                """,
                (task, payload, count, queues, len(queues)),
            )

    def finish(self, count: int, seconds: float = 120) -> None:
        """Wait until all jobs have ended. Fail unless all of them completed at the first try."""
        deadline = time.monotonic() + seconds
        while True:
            [row] = self.query(
                """
                SELECT count(*), count(*) FILTER (WHERE status = 'completed'),
                    count(*) FILTER (WHERE status IN ('completed', 'failed', 'cancelled')),
                    (SELECT count(*) FROM job_attempts WHERE job_id > %s)
                FROM jobs WHERE id > %s
                """,
                *(self.since, self.since),
            )
            total, completed, ended, attempts = row
            if ended == total:
                break
            if time.monotonic() > deadline:
                raise LoadTestError(f"{total - ended} of {total} jobs did not end")
            time.sleep(0.2)
        if not count == total == completed == attempts:
            raise LoadTestError(
                f"Expected {count} jobs, each completed at the first try. There are {total}, "
                f"with {completed} completed and {attempts} attempts"
            )

    def start_workers(self, count: int) -> None:
        """Leave this many running, each of which knows every queue and has run a few jobs."""
        self.compose(
            *("up", "--detach", "--wait", "--no-deps", "--no-recreate"),
            *("--scale", f"worker={count}", "worker"),
        )
        if count == 0:
            return
        deadline = time.monotonic() + 60
        while True:
            self.clear()
            jobs = 40 * count
            self.add_jobs(jobs, list(self._queues), "hello", '{"name": "Ada"}')
            self.finish(jobs)
            [(slots,)] = self.query("SELECT sum(slots) FROM workers WHERE stopped_at IS NULL")
            [(busy,)] = self.query(
                "SELECT count(DISTINCT worker_id) FROM job_attempts a JOIN workers w"
                " ON w.id = a.worker_id WHERE w.stopped_at IS NULL AND a.job_id > %s",
                self.since,
            )
            if busy == count and slots:
                break
            if time.monotonic() > deadline:
                raise LoadTestError(f"Only {busy} of {count} workers took jobs")
        self.clear()
