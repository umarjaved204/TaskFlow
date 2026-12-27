from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    # Each slot runs one job at a time in a Python process of its own.
    worker_slots: int = Field(default=4, ge=1)
    # How long a stopping worker lets its jobs run before it gives them back.
    shutdown_seconds: int = Field(default=330, ge=0)
    task_modules: str = ""  # comma-separated; only workers need it
