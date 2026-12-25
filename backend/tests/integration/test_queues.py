from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from taskflow.api.app import create_app
from taskflow.services.api_keys import create_key
from taskflow.services.applications import create_application

URL = "/api/v1/queues"


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


def new_app(engine: Engine) -> dict[str, str]:
    """Create an application and return the headers that authenticate it."""
    name = f"app-{uuid4()}"
    with Session(engine) as session, session.begin():
        create_application(session, name, actor="test")
        key = create_key(session, name, "k", expires_at=None, actor="test")
    return {"Authorization": f"Bearer {key}"}


def names(client: TestClient, headers: dict[str, str]) -> list[str]:
    return [queue["name"] for queue in client.get(URL, headers=headers).json()["items"]]


def test_create_get_and_list(engine: Engine, client: TestClient) -> None:
    app = new_app(engine)
    created = client.post(URL, headers=app, json={"name": "emails", "default_timeout_seconds": 60})
    assert created.status_code == 201
    assert created.json()["default_timeout_seconds"] == 60
    assert client.get(f"{URL}/emails", headers=app).json() == created.json()

    defaulted = client.post(URL, headers=app, json={"name": "a"})
    assert defaulted.json()["default_timeout_seconds"] == 300
    assert names(client, app) == ["a", "emails"]


def test_a_duplicate_name_is_a_conflict_and_changes_nothing(
    engine: Engine, client: TestClient
) -> None:
    app = new_app(engine)
    client.post(URL, headers=app, json={"name": "emails", "default_timeout_seconds": 60})
    again = client.post(URL, headers=app, json={"name": "emails", "default_timeout_seconds": 90})
    assert again.status_code == 409
    assert again.json() == {
        "error": {"code": "conflict", "message": "A queue named 'emails' already exists."}
    }
    assert client.get(f"{URL}/emails", headers=app).json()["default_timeout_seconds"] == 60


def test_only_one_of_many_simultaneous_creates_wins(engine: Engine, client: TestClient) -> None:
    app, barrier = new_app(engine), Barrier(8)

    def create(_: int) -> int:
        barrier.wait(timeout=10)
        return client.post(URL, headers=app, json={"name": "race"}).status_code

    with ThreadPoolExecutor(8) as pool:
        assert sorted(pool.map(create, range(8))) == [201] + [409] * 7
    assert names(client, app) == ["race"]


def test_another_applications_queue_is_invisible(engine: Engine, client: TestClient) -> None:
    app_a, app_b = new_app(engine), new_app(engine)
    client.post(URL, headers=app_b, json={"name": "secret", "default_timeout_seconds": 60})

    theirs = client.get(f"{URL}/secret", headers=app_a)
    missing = client.get(f"{URL}/no-such-queue", headers=app_a)
    assert theirs.status_code == 404
    assert theirs.json() == missing.json()  # nothing reveals that the queue exists
    assert names(client, app_a) == []

    # Names are per application, so A can use the same one without touching B's.
    assert client.post(URL, headers=app_a, json={"name": "secret"}).status_code == 201
    assert client.get(f"{URL}/secret", headers=app_b).json()["default_timeout_seconds"] == 60


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "body.name"),
        ({"name": ""}, "body.name"),
        ({"name": "Has Capitals"}, "body.name"),
        ({"name": "a/b"}, "body.name"),
        ({"name": "trailing\n"}, "body.name"),
        ({"name": "nul\x00"}, "body.name"),
        ({"name": "x" * 64}, "body.name"),
        ({"name": "ok", "default_timeout_seconds": 0}, "body.default_timeout_seconds"),
        ({"name": "ok", "default_timeout_seconds": 3601}, "body.default_timeout_seconds"),
        ({"name": "ok", "default_timeout": 60}, "body.default_timeout"),
        ({"name": "ok", "application_id": "someone-else"}, "body.application_id"),
    ],
)
def test_invalid_queues_are_refused(
    engine: Engine, client: TestClient, body: dict[str, Any], field: str
) -> None:
    app = new_app(engine)
    response = client.post(URL, headers=app, json=body)
    assert response.status_code == 422
    assert [detail["field"] for detail in response.json()["error"]["details"]] == [field]
    assert names(client, app) == []


def test_every_error_has_the_same_shape(engine: Engine, client: TestClient) -> None:
    app = new_app(engine)
    client.post(URL, headers=app, json={"name": "taken"})
    responses = {
        "unauthorized": client.get(URL),
        "not_found": client.get(f"{URL}/missing", headers=app),
        "method_not_allowed": client.delete(URL, headers=app),
        "conflict": client.post(URL, headers=app, json={"name": "taken"}),
        "validation_failed": client.post(URL, headers=app, content="{not json"),
    }
    assert [r.status_code for r in responses.values()] == [401, 404, 405, 409, 422]
    for code, response in responses.items():
        assert set(response.json()) == {"error"}
        error = response.json()["error"]
        assert error["code"] == code
        assert error["message"]
        assert ("details" in error) == (code == "validation_failed")
    assert client.get("/no/such/path").json()["error"]["code"] == "not_found"
    assert responses["method_not_allowed"].headers["Allow"]


def test_rejected_input_is_not_sent_back(engine: Engine, client: TestClient) -> None:
    body = {"name": "ok", "default_timeout_seconds": "do-not-repeat-this"}
    response = client.post(URL, headers=new_app(engine), json=body)
    assert response.status_code == 422
    assert "do-not-repeat-this" not in response.text


def test_openapi_describes_the_endpoints(client: TestClient) -> None:
    create = client.get("/openapi.json").json()["paths"][URL]["post"]
    assert create["security"] == [{"HTTPBearer": []}]
    for status in ("401", "409", "422"):
        schema = create["responses"][status]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorBody"}
