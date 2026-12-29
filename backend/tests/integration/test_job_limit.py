from collections.abc import Callable
from threading import Thread
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, event, func, insert, select, text, update
from sqlalchemy.orm import Session

from taskflow.db.models import Job, Queue, Schedule
from taskflow.domain.states import JobStatus, Overlap
from taskflow.engine.fire import fire_batch
from taskflow.engine.submit import is_full

type Headers = dict[str, str]

URL = "/api/v1/jobs"


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers], monkeypatch: Any) -> Headers:
    """An application with a queue called "q", which may have two unfinished jobs."""
    settings = client.app.state.settings  # type: ignore[attr-defined]
    monkeypatch.setattr(settings, "max_unfinished_jobs_per_application", 2)
    return with_queue(client, new_app())


def with_queue(client: TestClient, headers: Headers) -> Headers:
    assert client.post("/api/v1/queues", headers=headers, json={"name": "q"}).status_code == 201
    return headers


def submit(client: TestClient, app: Headers, key: str | None = None, **fields: Any) -> Response:
    headers = app if key is None else {**app, "Idempotency-Key": key}
    return client.post(URL, headers=headers, json={"queue": "q", "task": "t", **fields})


def test_one_job_too_many_is_refused_until_another_has_finished(
    client: TestClient, app: Headers, new_app: Callable[[], Headers]
) -> None:
    first = submit(client, app).json()["id"]
    assert submit(client, app, run_at="2027-06-01T00:00:00Z").status_code == 201  # counts too
    refused = submit(client, app)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "job_limit_reached"
    assert "at most 2 unfinished" in refused.json()["error"]["message"]
    assert len(client.get(URL, headers=app).json()["items"]) == 2
    assert submit(client, with_queue(client, new_app())).status_code == 201

    assert client.post(f"{URL}/{first}/cancel", headers=app).status_code == 200
    assert submit(client, app).status_code == 201


def test_at_the_limit_a_repeated_submission_returns_its_job(
    client: TestClient, app: Headers
) -> None:
    first = submit(client, app, "a", payload=1)
    submit(client, app)
    repeated = submit(client, app, "a", payload=1)
    assert repeated.status_code == 200
    assert repeated.json()["id"] == first.json()["id"]
    assert submit(client, app, "a", payload=2).json()["error"]["code"] == "idempotency_key_reused"
    # A refused key is not used up.
    assert submit(client, app, "b").status_code == 409
    client.post(f"{URL}/{first.json()['id']}/cancel", headers=app)
    assert submit(client, app, "b").status_code == 201


def test_0_turns_the_limit_off(client: TestClient, app: Headers, monkeypatch: Any) -> None:
    settings = client.app.state.settings  # type: ignore[attr-defined]
    monkeypatch.setattr(settings, "max_unfinished_jobs_per_application", 0)
    assert [submit(client, app).status_code for _ in range(4)] == [201] * 4


def test_submissions_do_not_wait_for_each_other(
    client: TestClient, app: Headers, engine: Engine
) -> None:
    job_id = UUID(submit(client, app).json()["id"])
    with engine.connect() as connection:
        # Another submission of the same application that has not committed yet.
        columns = (Job.application_id, Job.queue_id, Job.task, Job.payload, Job.status)
        copied = select(*columns, Job.timeout_seconds, Job.max_retries).where(Job.id == job_id)
        names = [str(column.key) for column in copied.selected_columns]
        connection.execute(insert(Job).from_select(names, copied))
        answers: list[int] = []
        # It cannot see the other one, so this makes three.
        submission = Thread(
            target=lambda: answers.append(submit(client, app).status_code), daemon=True
        )
        submission.start()
        submission.join(10)
        connection.rollback()  # first, or a submission that waits would never end
        assert answers == [201]


def test_a_schedule_skips_its_runs_while_the_application_is_full(
    engine: Engine, queue_id: UUID, add_jobs: Callable[..., set[str]], output: Any
) -> None:
    with engine.begin() as connection:
        application_id = connection.scalar(select(Queue.application_id).where(Queue.id == queue_id))
        schedule_id = connection.scalar(
            insert(Schedule)
            .values(
                application_id=application_id,
                queue_id=queue_id,
                name="s",
                cron="0 0 1 1 *",
                timezone="UTC",
                task="t",
                payload={},
                priority=0,
                overlap=Overlap.ALLOW,
                next_run_at=func.now(),
            )
            .returning(Schedule.id)
        )

    def fire() -> int:
        """Return how many jobs the schedule has after its next run."""
        with engine.begin() as connection:
            this = Schedule.id == schedule_id
            connection.execute(update(Schedule).where(this).values(next_run_at=func.now()))
        fire_batch(engine, 2)
        with engine.connect() as connection:
            assert connection.scalar(select(Schedule.next_run_at > func.now()).where(this))
            count = select(func.count()).where(Job.schedule_id == schedule_id)
            return connection.execute(count).scalar_one()

    add_jobs(engine, queue_id, 2)
    assert fire() == 0
    assert "too many unfinished jobs" in output.getvalue()
    with engine.begin() as connection:
        ended = {"status": JobStatus.COMPLETED, "finished_at": func.now()}
        connection.execute(update(Job).where(Job.queue_id == queue_id).values(ended))
    assert fire() == 1


def test_counting_uses_the_index_even_in_a_prepared_statement(
    engine: Engine,
    queue_id: UUID,
    new_queue: Callable[[], UUID],
    add_jobs: Callable[..., set[str]],
) -> None:
    add_jobs(engine, queue_id, 100)
    # With these, Postgres expects far more unfinished jobs among the finished ones than there are.
    add_jobs(engine, new_queue(), 9000)
    with engine.begin() as connection:
        application_id = connection.scalar(select(Queue.application_id).where(Queue.id == queue_id))
        connection.execute(
            text(
                "INSERT INTO jobs (application_id, queue_id, task, payload, status,"
                " timeout_seconds, max_retries, finished_at) SELECT application_id, id, 't', '1',"
                " 'completed', 60, 0, now() FROM queues, generate_series(1, 20000)"
                " WHERE id = :id"
            ),
            {"id": queue_id},
        )
        connection.execute(text("ANALYZE jobs"))
    assert application_id is not None
    sent: list[tuple[str, Any]] = []

    def remember(_c: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        sent.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", remember)
    with Session(engine) as session:
        assert is_full(session, application_id, 100)
        assert not is_full(session, application_id, 101)
    event.remove(engine, "before_cursor_execute", remember)
    with engine.connect() as connection:
        connection.execute(text("SET plan_cache_mode = force_generic_plan"))
        statement, parameters = sent[0]
        for name in parameters:
            statement = statement.replace(f"%({name})s", "%s")
        driver = connection.connection.driver_connection
        assert driver is not None
        plan = "\n".join(
            row[0]
            for row in driver.execute(
                f"EXPLAIN {statement}", list(parameters.values()), prepare=True
            )
        )
    assert "ix_jobs_unfinished" in plan, plan
