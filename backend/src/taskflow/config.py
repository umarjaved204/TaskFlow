from typing import Annotated

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _keep_a_week(days: int) -> int:
    if 0 < days < 7:
        raise ValueError("Must be 0, to keep everything, or at least 7: the analytics show a week")
    return days


class Settings(BaseSettings):
    """Read from TASKFLOW_* variables, then from the repository's .env file."""

    model_config = SettingsConfigDict(env_prefix="TASKFLOW_", env_file="../.env", extra="ignore")

    # Secret because both URLs contain passwords.
    database_url: SecretStr
    redis_url: SecretStr
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    # The database pool has a connection for each, so a request thread never waits for one.
    api_threads: int = Field(default=20, ge=1)
    # From `taskflow.admin hash-password`. Without it, nobody can sign in to the dashboard.
    admin_password_hash: SecretStr = SecretStr("")
    # Lets anyone read all jobs, with their payloads and results, without a password.
    demo: bool = False
    # Where browsers open the dashboard, separated by commas.
    dashboard_origins: str = (
        "http://localhost:8000,http://127.0.0.1:8000,http://localhost:5173,http://127.0.0.1:5173"
    )
    # The built dashboard. The image sets it; without it, the API serves no dashboard.
    dashboard_dir: str = ""
    # Whose X-Forwarded-For header to believe, separated by commas.
    trusted_proxies: str = ""
    # Every worker watches every queue, so each one makes every pop a little slower.
    max_queues_per_application: int = Field(default=20, ge=1)
    max_schedules_per_application: int = Field(default=100, ge=1)
    # An application's jobs that have not ended. 0 turns the limit off.
    max_unfinished_jobs_per_application: int = Field(default=10_000, ge=0)
    # Of one application, over all its keys. 0 turns the limit off.
    rate_limit_per_minute: int = Field(default=1200, ge=0)
    # How long the scheduler keeps finished jobs. With 0, it deletes no old records of any kind.
    job_retention_days: Annotated[int, Field(ge=0, le=36500), AfterValidator(_keep_a_week)] = 30
    # Each slot runs one job at a time in a Python process of its own.
    worker_slots: int = Field(default=4, ge=1)
    # Such as shop/emails,shop/reports. Empty means every queue of every application.
    worker_queues: str = ""
    # How long a stopping worker lets its jobs run before it gives them back.
    shutdown_seconds: int = Field(default=330, ge=0)
    task_modules: str = ""  # comma-separated; only workers need it
