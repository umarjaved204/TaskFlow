from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select, update

from taskflow.db.models import Job
from taskflow.domain.json_values import MAX_BYTES, MAX_DEPTH
from taskflow.domain.states import FINISHED, JobStatus
from taskflow.engine.claim import claim
from taskflow.engine.finish import Outcome, finish

type Headers = dict[str, str]

URL = "/api/v1/jobs"


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    """An application with a queue called "q"."""
    headers = new_app()
    client.post(
        "/api/v1/queues", headers=headers, json={"name": "q", "default_timeout_seconds": 60}
    )
    return headers


def submit(client: TestClient, app: Headers, **fields: Any) -> Response:
    return client.post(URL, headers=app, json={"queue": "q", "task": "t", **fields})


def submit_raw(client: TestClient, app: Headers, payload: bytes) -> Response:
    body = b'{"queue": "q", "task": "t", "payload": ' + payload + b"}"
    return client.post(URL, headers={**app, "Content-Type": "application/json"}, content=body)


def get(client: TestClient, app: Headers, job: dict[str, Any]) -> dict[str, Any]:
    """Look the job up. It may have been dispatched meanwhile, so the status is not compared."""
    found: dict[str, Any] = client.get(f"{URL}/{job['id']}", headers=app).json()
    assert found["status"] in ("pending", "queued")
    return {**found, "status": job["status"]}


def count(client: TestClient, app: Headers) -> int:
    return len(client.get(URL, headers=app).json()["items"])


def test_submit_then_get(client: TestClient, app: Headers) -> None:
    payload = {"to": ["é", 1, 1.5, None, True], "text": "\\u0000 is fine as plain text"}
    created = submit(client, app, payload=payload)
    assert created.status_code == 201
    job = created.json()
    assert job["payload"] == payload
    assert (job["queue"], job["task"], job["status"]) == ("q", "t", "pending")
    assert job["timeout_seconds"] == 60  # from the queue
    assert get(client, app, job) == job

    assert submit(client, app, timeout_seconds=5).json()["timeout_seconds"] == 5


def test_a_job_takes_the_queues_retry_limit_unless_it_has_its_own(
    engine: Engine, client: TestClient, app: Headers
) -> None:
    def stored(**fields: int) -> int | None:
        job_id = submit(client, app, **fields).json()["id"]
        with engine.connect() as connection:
            return connection.scalar(select(Job.max_retries).where(Job.id == UUID(job_id)))

    assert stored() == 5
    assert stored(max_retries=0) == 0  # not mistaken for "not set"
    assert stored(max_retries=20) == 20
    for refused in (-1, 21):
        assert submit(client, app, max_retries=refused).status_code == 422


def test_priority_is_0_to_9_and_0_by_default(client: TestClient, app: Headers) -> None:
    assert submit(client, app).json()["priority"] == 0
    assert submit(client, app, priority=9).json()["priority"] == 9
    listed = client.get(URL, headers=app).json()["items"]
    assert [job["priority"] for job in listed] == [9, 0]
    for refused in (-1, 10, 1.5, None):
        assert submit(client, app, priority=refused).status_code == 422
    assert count(client, app) == 2


def test_an_unknown_queue_is_not_found(client: TestClient, app: Headers) -> None:
    response = submit(client, app, queue="nope")
    assert response.status_code == 404
    assert response.json()["error"]["message"] == "There is no such queue."
    assert count(client, app) == 0


@pytest.mark.parametrize(
    "payload",
    [
        b"{not json",
        b"NaN",
        b"[Infinity]",
        b"-Infinity",
        b"1e400",
        rb'"nul \u0000"',
        rb'{"nul \u0000": 1}',
        rb'"half a pair \ud800"',
        b'"bad utf-8 \xff"',
        b"9" * 5000,
        b"[" * (MAX_DEPTH + 1) + b"]" * (MAX_DEPTH + 1),
        b"[" * 100_000 + b"]" * 100_000,
        b"[" * 500_000,
    ],
    ids=lambda payload: payload[:14].decode(errors="replace"),
)
def test_payloads_that_cannot_be_stored_are_refused(
    client: TestClient, app: Headers, payload: bytes
) -> None:
    response = submit_raw(client, app, payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert response.json()["error"]["details"]
    assert count(client, app) == 0


def test_the_deepest_allowed_payload_survives_the_round_trip(
    client: TestClient, app: Headers
) -> None:
    created = submit_raw(client, app, b"[" * MAX_DEPTH + b"]" * MAX_DEPTH)
    assert created.status_code == 201
    assert get(client, app, created.json()) == created.json()


def test_size_limits(client: TestClient, app: Headers) -> None:
    assert submit(client, app, payload="x" * (MAX_BYTES - 2)).status_code == 201
    over_payload_limit = submit(client, app, payload="x" * (MAX_BYTES - 1))
    over_body_limit = submit(client, app, payload="x" * 2_000_000)
    for response in (over_payload_limit, over_body_limit):
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "too_large"
        assert response.headers["X-Request-ID"]
    assert "payload" in over_payload_limit.json()["error"]["message"]
    assert "request body" in over_body_limit.json()["error"]["message"]  # stopped while reading
    assert count(client, app) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"task": ""},
        {"task": "has space"},
        {"task": "x" * 201},
        {"timeout_seconds": 0},
        {"timeout_seconds": 3601},
        {"status": "completed"},
        {"application_id": "someone-else"},
    ],
    ids=str,
)
def test_invalid_fields_are_refused(
    client: TestClient, app: Headers, fields: dict[str, Any]
) -> None:
    assert submit(client, app, **fields).status_code == 422
    assert count(client, app) == 0


def test_paging_is_not_disturbed_by_new_jobs(client: TestClient, app: Headers) -> None:
    earlier = [submit(client, app).json()["id"] for _ in range(25)]
    seen: list[str] = []
    cursor: dict[str, str] = {}
    pages = 0
    while True:
        page = client.get(URL, headers=app, params={"limit": "10", **cursor}).json()
        seen += [job["id"] for job in page["items"]]
        pages += 1
        if page["next_cursor"] is None:
            break
        cursor = {"cursor": page["next_cursor"]}
        for _ in range(3):
            submit(client, app)
    assert seen == earlier[::-1]  # each once, newest first
    assert pages == 3


def test_a_full_last_page_has_no_next_page(client: TestClient, app: Headers) -> None:
    for _ in range(2):
        submit(client, app)
    page = client.get(URL, headers=app, params={"limit": 2}).json()
    assert len(page["items"]) == 2
    assert page["next_cursor"] is None


def test_filters(engine: Engine, client: TestClient, app: Headers) -> None:
    client.post("/api/v1/queues", headers=app, json={"name": "other"})
    done, failed = submit(client, app).json()["id"], submit(client, app).json()["id"]
    elsewhere = submit(client, app, queue="other").json()["id"]
    with engine.begin() as connection:
        for job_id, status in (
            (done, JobStatus.COMPLETED),
            (failed, JobStatus.FAILED),
            (elsewhere, JobStatus.FAILED),
        ):
            connection.execute(
                update(Job)
                .where(Job.id == UUID(job_id))
                .values(status=status, finished_at=func.now() if status in FINISHED else None)
            )

    def ids(**params: str) -> list[str]:
        response = client.get(URL, headers=app, params=params)
        return [job["id"] for job in response.json()["items"]]

    assert ids() == [elsewhere, failed, done]
    assert ids(queue="q") == [failed, done]
    assert ids(status="completed") == [done]
    assert ids(status="failed", queue="q") == [failed]
    assert client.get(URL, headers=app, params={"queue": "nope"}).status_code == 404
    for bad in ({"status": "nope"}, {"limit": "0"}, {"limit": "201"}, {"cursor": "nope"}):
        assert client.get(URL, headers=app, params=bad).status_code == 422


def test_another_applications_job_is_invisible(
    client: TestClient, app: Headers, new_app: Callable[[], Headers]
) -> None:
    job_id = submit(client, app).json()["id"]
    outsider = new_app()
    theirs = client.get(f"{URL}/{job_id}", headers=outsider)
    missing = client.get(f"{URL}/{uuid4()}", headers=outsider)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert count(client, outsider) == 0
    assert submit(client, outsider).status_code == 404  # nor can it use the queue
    assert client.get(URL, headers=outsider, params={"queue": "q"}).status_code == 404
    assert client.get(URL, headers=outsider, params={"cursor": job_id}).json()["items"] == []


def ending(job: dict[str, Any]) -> tuple[Any, ...]:
    return job["status"], job["result"], job["error_type"], job["error_message"]


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (Outcome({"sent": [1, None]}), ("completed", {"sent": [1, None]}, None, None)),
        (Outcome(None), ("completed", None, None, None)),
        (Outcome(None, "ValueError", "no"), ("failed", None, "ValueError", "no")),
    ],
    ids=["result", "null result", "error"],
)
def test_a_finished_job_shows_how_it_ended(
    engine: Engine,
    client: TestClient,
    app: Headers,
    worker_id: UUID,
    outcome: Outcome,
    expected: tuple[Any, ...],
) -> None:
    job = submit(client, app, max_retries=0).json()
    url = f"{URL}/{job['id']}"

    def attempts() -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = client.get(f"{url}/attempts", headers=app).json()["items"]
        return items

    assert ending(job) == ("pending", None, None, None)
    assert attempts() == []

    claimed = claim(engine, worker_id, UUID(job["id"]))
    assert claimed is not None
    assert ending(client.get(url, headers=app).json()) == ("running", None, None, None)
    [running] = attempts()
    assert running["started_at"]
    assert (running["attempt"], running["ready_at"]) == (1, job["ready_at"])
    assert (running["finished_at"], running["error_type"]) == (None, None)

    assert finish(engine, claimed, outcome)
    assert ending(client.get(url, headers=app).json()) == expected
    [finished] = attempts()
    assert finished["finished_at"] > finished["started_at"]
    assert (finished["error_type"], finished["error_message"]) == expected[2:]


def test_attempts_are_listed_in_order_and_the_job_shows_the_latest(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    job_id = UUID(submit(client, app).json()["id"])
    for message in ("first", "second"):
        claimed = claim(engine, worker_id, job_id)
        assert claimed is not None
        finish(engine, claimed, Outcome(None, "E", message))
        if message == "first":  # skip the backoff
            with engine.begin() as connection:
                connection.execute(
                    update(Job).where(Job.id == job_id).values(status=JobStatus.QUEUED)
                )
    items = client.get(f"{URL}/{job_id}/attempts", headers=app).json()["items"]
    assert [(item["attempt"], item["error_message"]) for item in items] == [
        (1, "first"),
        (2, "second"),
    ]
    assert client.get(f"{URL}/{job_id}", headers=app).json()["error_message"] == "second"


def test_a_job_that_succeeds_on_its_third_attempt_keeps_the_failures_in_its_history(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    submitted = submit(client, app).json()
    assert (submitted["max_retries"], submitted["failure_count"]) == (5, 0)
    url = f"{URL}/{submitted['id']}"
    job_id = UUID(submitted["id"])
    for outcome in (Outcome(None, "E", "first"), Outcome(None, "E", "second"), Outcome("ok")):
        with engine.begin() as connection:  # skip the backoff
            connection.execute(update(Job).where(Job.id == job_id).values(status=JobStatus.QUEUED))
        claimed = claim(engine, worker_id, job_id)
        assert claimed is not None
        finish(engine, claimed, outcome)
        if outcome.error_type is not None:
            waiting = client.get(url, headers=app).json()
            assert ending(waiting) == ("retrying", None, "E", outcome.error_message)
            assert waiting["failure_reason"] is None

    job = client.get(url, headers=app).json()
    assert ending(job) == ("completed", "ok", None, None)
    assert (job["failure_count"], job["failure_reason"]) == (2, None)
    items = client.get(f"{url}/attempts", headers=app).json()["items"]
    assert [(item["outcome"], item["error_message"]) for item in items] == [
        ("failed", "first"),
        ("failed", "second"),
        ("completed", None),
    ]
    assert 2.5 <= items[0]["retry_delay_seconds"] <= 5 <= items[1]["retry_delay_seconds"] <= 10
    assert items[2]["retry_delay_seconds"] is None


def test_a_failed_job_shows_why_it_is_not_retried(
    engine: Engine, client: TestClient, app: Headers, worker_id: UUID
) -> None:
    for max_retries, retryable in ((0, True), (5, False)):
        job_id = submit(client, app, max_retries=max_retries).json()["id"]
        claimed = claim(engine, worker_id, UUID(job_id))
        assert claimed is not None
        assert (
            client.get(f"{URL}/{job_id}/attempts", headers=app).json()["items"][0]["outcome"]
            is None
        )
        finish(engine, claimed, Outcome(None, "E", "no", retryable))
        reason = "retries_exhausted" if retryable else "non_retryable"
        assert client.get(f"{URL}/{job_id}", headers=app).json()["failure_reason"] == reason
        [newest, *_] = client.get(URL, headers=app, params={"status": "failed"}).json()["items"]
        assert (newest["id"], newest["failure_reason"]) == (job_id, reason)


def test_attempts_of_another_applications_job_look_missing(
    client: TestClient, app: Headers, new_app: Callable[[], Headers]
) -> None:
    job_id = submit(client, app).json()["id"]
    outsider = new_app()
    theirs = client.get(f"{URL}/{job_id}/attempts", headers=outsider)
    missing = client.get(f"{URL}/{uuid4()}/attempts", headers=outsider)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()


def test_lists_leave_payloads_and_results_out(client: TestClient, app: Headers) -> None:
    submit(client, app, payload="big")
    [job] = client.get(URL, headers=app).json()["items"]
    assert "payload" not in job
    assert "result" not in job
