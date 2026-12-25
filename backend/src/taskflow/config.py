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
    # Every worker watches every queue, so each one makes every pop a little slower.
    max_queues_per_application: int = Field(default=20, ge=1)
