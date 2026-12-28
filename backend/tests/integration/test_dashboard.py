from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskflow.api.app import create_app

PAGE = "<title>TaskFlow</title>"


@pytest.fixture
def browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    built = tmp_path / "dashboard"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text(PAGE)
    (built / "docs.html").write_text("API docs")
    (built / "assets" / "index-1a2b.js").write_text("run()")
    (tmp_path / "secret.txt").write_text("secret")
    monkeypatch.setenv("TASKFLOW_DASHBOARD_DIR", str(built))
    with TestClient(create_app()) as client:
        yield client


@pytest.mark.parametrize("path", ["/", "/workers", "/applications/some-id/jobs", "/apiary"])
def test_the_address_of_every_screen_opens_the_dashboard(browser: TestClient, path: str) -> None:
    response = browser.get(path)
    assert (response.status_code, response.text) == (200, PAGE)
    assert response.headers["Cache-Control"] == "no-cache"
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'none'; script-src 'self';" in policy
    assert "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy


def test_only_assets_are_cached_and_a_missing_one_is_not_the_page(browser: TestClient) -> None:
    found = browser.get("/assets/index-1a2b.js")
    assert (found.status_code, found.text) == (200, "run()")
    assert "immutable" in found.headers["Cache-Control"]
    assert browser.get("/assets/index-old.js").status_code == 404


def test_the_api_answers_as_it_does_without_the_dashboard(
    browser: TestClient, client: TestClient
) -> None:
    for method, path, status in (
        ("GET", "/api", 404),
        ("GET", "/api/nope", 404),
        ("GET", "/api/admin/v1/nope", 404),
        ("DELETE", "/api/v1/queues", 405),
        ("POST", "/workers", 404),
        ("GET", "/healthz", 200),
        ("GET", "/openapi.json", 200),
    ):
        with_it, without = browser.request(method, path), client.request(method, path)
        assert with_it.status_code == without.status_code == status, path
        assert with_it.text == without.text, path
        assert "Content-Security-Policy" not in with_it.headers, path


def test_the_api_docs_run_only_our_own_scripts(browser: TestClient) -> None:
    response = browser.get("/docs")
    assert (response.status_code, response.text) == (200, "API docs")
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'none'; script-src 'self'; style-src" in policy
    assert "frame-ancestors 'none'" in policy
    assert browser.get("/redoc").text == PAGE  # FastAPI's page is off, so this is just no screen


def test_files_outside_the_dashboard_stay_private(browser: TestClient) -> None:
    for path in ("/%2e%2e/secret.txt", "/..%2fsecret.txt", "/assets/..%2f..%2fsecret.txt"):
        assert "secret" not in browser.get(path).text, path
