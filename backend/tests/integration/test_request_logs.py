import io
import json
import logging
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from taskflow.api.app import create_app
from taskflow.observability.logs import JsonFormatter

KEY = "tf_abcd1234_do-not-log-this-secret"
HEADERS = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def output() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    # The test client logs its own request URLs in this process.
    handler.addFilter(lambda record: not record.name.startswith("httpx2"))
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    yield stream
    root.removeHandler(handler)
    root.setLevel(level)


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
    assert response.json() == {"detail": "Internal server error"}
    error, finished = lines_for(output.getvalue(), response.headers["X-Request-ID"])
    assert "DivisionByZero" in error["traceback"]
    assert finished["status"] == 500
    assert KEY not in output.getvalue()


def test_real_server_output_is_all_json_and_never_contains_the_key(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    log = tmp_path / "server.log"
    with log.open("wb") as stream:
        server = subprocess.Popen(
            [sys.executable, "-m", "taskflow.api"],
            env={**os.environ, "TASKFLOW_API_PORT": str(port)},
            stdout=stream,
            stderr=stream,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    httpx2.get(f"{base}/healthz")
                    break
                except httpx2.TransportError:
                    assert server.poll() is None, log.read_text()
                    assert time.monotonic() < deadline, log.read_text()
                    time.sleep(0.2)
            ready = httpx2.get(f"{base}/readyz", params={"key": KEY}, headers=HEADERS)
            missing = httpx2.post(f"{base}/nope", headers=HEADERS, json={"key": KEY})
        finally:
            server.terminate()
            server.wait(timeout=10)

    output = log.read_text()
    assert (ready.status_code, missing.status_code) == (200, 404)
    for response, path in ((ready, "/readyz"), (missing, "/nope")):
        [line] = lines_for(output, response.headers["X-Request-ID"])
        assert (line["path"], line["status"]) == (path, response.status_code)
    assert "Uvicorn running" in output  # the server's own lines are JSON too
    assert KEY not in output
