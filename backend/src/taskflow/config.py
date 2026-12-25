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
    # Also the size of the database pool, so a request thread never waits for a connection.
    api_threads: int = Field(default=20, ge=1)
