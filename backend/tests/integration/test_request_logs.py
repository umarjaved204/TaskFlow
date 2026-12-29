import io
import json
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from taskflow.api.app import create_app

KEY = "tf_abcd1234_do-not-log-this-secret"
HEADERS = {"Authorization": f"Bearer {KEY}"}


def lines_for(output: str, request_id: str) -> list[dict[str, Any]]:
    entries = [json.loads(line) for line in output.splitlines()]
    return [entry for entry in entries if entry.get("request_id") == request_id]


@pytest.fixture
def app() -> FastAPI:
    app = create_app()

    @app.get("/logs-a-line")
    def logs_a_line() -> None:
        logging.getLogger("handler").info("from the thread pool")

    @app.post("/fails")
    def fails() -> None:
        with app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1 / 0, CAST(:payload AS text)"), {"payload": KEY})

    return app


def test_lines_logged_by_a_route_carry_the_request_id(app: FastAPI, output: io.StringIO) -> None:
    with TestClient(app) as client:
        first, second = client.get("/logs-a-line"), client.get("/logs-a-line")
    assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]
    for response in (first, second):
        lines = lines_for(output.getvalue(), response.headers["X-Request-ID"])
        assert [line["message"] for line in lines] == ["from the thread pool", "Request finished"]
        assert lines[1]["status"] == 200


def test_an_unhandled_error_is_logged_with_the_id_the_client_got(
    app: FastAPI, output: io.StringIO
) -> None:
    with TestClient(app) as client:
        response = client.post("/fails", params={"key": KEY}, headers=HEADERS, json={"key": KEY})
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_server_error", "message": "Internal server error."}
    }
    error, finished = lines_for(output.getvalue(), response.headers["X-Request-ID"])
    assert "DivisionByZero" in error["traceback"]
    assert finished["status"] == 500
    assert KEY not in output.getvalue()


def test_a_row_that_postgres_refuses_stays_out_of_the_log(
    engine: Engine, new_app: Callable[[], dict[str, str]], output: io.StringIO
) -> None:
    with TestClient(create_app()) as client:
        headers = new_app()
        client.post("/api/v1/queues", headers=headers, json={"name": "q"})
        with engine.begin() as connection:
            rule = "ALTER TABLE jobs ADD CONSTRAINT rule CHECK (task <> 'refused') NOT VALID"
            connection.execute(text(rule))
        try:
            job = {"queue": "q", "task": "refused", "payload": {"card": "a-secret-number"}}
            response = client.post("/api/v1/jobs", headers=headers, json=job)
        finally:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE jobs DROP CONSTRAINT rule"))
    assert response.status_code == 500
    [error, _] = lines_for(output.getvalue(), response.headers["X-Request-ID"])
    assert 'violates check constraint "rule"' in error["traceback"]  # still says what is wrong
    assert "a-secret-number" not in output.getvalue()
    assert "Failing row" not in output.getvalue()


def test_every_answer_forbids_guessing_its_type(app: FastAPI) -> None:
    with TestClient(app) as client:
        for method, path, status in (
            ("GET", "/openapi.json", 200),
            ("GET", "/healthz", 200),
            ("GET", "/api/v1/jobs", 401),
            ("GET", "/nope", 404),
            ("POST", "/fails", 500),
        ):
            response = client.request(method, path)
            assert response.status_code == status
            assert response.headers["X-Content-Type-Options"] == "nosniff", path


def test_a_slash_too_many_is_not_redirected_to_the_host_the_client_named(app: FastAPI) -> None:
    with TestClient(app, base_url="http://evil.example", follow_redirects=False) as client:
        for path in ("/api/v1/jobs/", "/api/admin/v1/session/", "/healthz/"):
            response = client.get(path)
            assert response.status_code == 404
            assert "Location" not in response.headers


def test_real_server_output_is_all_json_and_never_contains_the_key(
    run_api: Callable[..., AbstractContextManager[tuple[str, Path]]],
) -> None:
    with run_api() as (base, log):
        ready = httpx2.get(f"{base}/readyz", params={"key": KEY}, headers=HEADERS)
        missing = httpx2.post(f"{base}/nope", headers=HEADERS, json={"key": KEY})

    output = log.read_text()
    assert (ready.status_code, missing.status_code) == (200, 404)
    for response, path in ((ready, "/readyz"), (missing, "/nope")):
        [line] = lines_for(output, response.headers["X-Request-ID"])
        assert (line["path"], line["status"]) == (path, response.status_code)
    assert "Uvicorn running" in output  # the server's own lines are JSON too
    assert KEY not in output
