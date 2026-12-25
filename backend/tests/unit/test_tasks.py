from typing import Any
from uuid import UUID

import pytest

from taskflow.worker import tasks


def test_a_name_can_have_only_one_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "handlers", {})

    @tasks.task("a")
    def first(payload: Any, job_id: UUID, attempt: int) -> None: ...

    with pytest.raises(ValueError, match="two handlers for the task 'a'"):

        @tasks.task("a")
        def second(payload: Any, job_id: UUID, attempt: int) -> None: ...

    assert tasks.handlers == {"a": first}
