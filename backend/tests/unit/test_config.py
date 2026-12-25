import pytest
from pydantic import ValidationError

from taskflow.config import Settings


def test_urls_are_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TASKFLOW_DATABASE_URL", raising=False)
    monkeypatch.delenv("TASKFLOW_REDIS_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_passwords_do_not_appear_when_settings_are_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKFLOW_DATABASE_URL", "postgresql+psycopg://u:hunter2@db/x")
    monkeypatch.setenv("TASKFLOW_REDIS_URL", "redis://:hunter2@redis/0")
    settings = Settings(_env_file=None)
    assert "hunter2" not in f"{settings!r} {settings} {settings.model_dump_json()}"
    assert "hunter2" in settings.database_url.get_secret_value()
