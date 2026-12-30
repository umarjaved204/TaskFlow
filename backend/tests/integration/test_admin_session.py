import io
import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from pathlib import Path
from threading import Lock
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from taskflow.api.app import create_app
from taskflow.domain.passwords import PasswordHash

PASSWORD = "correct horse battery"  # noqa: S105
HASH = PasswordHash.create(PASSWORD, n=2)
URL = "/api/admin/v1/session"
ORIGIN = {"Origin": "http://localhost:8000"}


@pytest.fixture(autouse=True)
def clean(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKFLOW_ADMIN_PASSWORD_HASH", str(HASH))
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE admin_sessions, login_throttle"))


@pytest.fixture
def new_client() -> Iterator[Callable[[], TestClient]]:
    """A function that starts the API with the settings of that moment."""
    clients = []

    def create() -> TestClient:
        client = TestClient(create_app(), base_url="https://testserver")  # for the Secure cookie
        client.__enter__()
        clients.append(client)
        return client

    yield create
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(new_client: Callable[[], TestClient]) -> TestClient:
    return new_client()


def sign_in(client: TestClient, password: str = PASSWORD) -> Any:
    return client.post(URL, json={"password": password}, headers=ORIGIN)


def test_the_session_works_until_signing_out(client: TestClient) -> None:
    assert client.get(URL).status_code == 401
    started = sign_in(client)
    assert started.status_code == 201
    cookie = started.headers["Set-Cookie"]
    for part in ("HttpOnly", "Secure", "SameSite=strict", "Path=/api/admin;", "Max-Age=43200"):
        assert part in cookie
    assert client.get(URL).json() == started.json()

    token = client.cookies["taskflow_admin"]
    headers = {**ORIGIN, "X-CSRF-Token": started.json()["csrf_token"]}
    assert client.delete(URL, headers=headers).status_code == 204
    assert "taskflow_admin" not in client.cookies
    # Put the cookie back, as someone who copied it would.
    client.cookies.set("taskflow_admin", token)
    assert client.get(URL).status_code == 401


def test_signing_in_is_recorded_with_the_address(client: TestClient, engine: Engine) -> None:
    newest = text("SELECT id FROM audit_log ORDER BY id DESC LIMIT 1")
    with engine.connect() as connection:
        before = connection.scalar(newest)
        sign_in(client, "wrong")
        assert connection.scalar(newest) == before  # guesses would fill the log
        sign_in(client)
    [record] = client.get("/api/admin/v1/audit", params={"limit": 1}).json()["items"]
    assert (record["actor"], record["action"], record["target"], record["application"]) == (
        *("admin", "admin.sign_in", "address:testclient"),
        None,
    )


def test_the_database_holds_no_session_token(client: TestClient, engine: Engine) -> None:
    sign_in(client)
    token = client.cookies["taskflow_admin"]
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT s::text, encode(token_hash, 'escape') FROM admin_sessions s")
        ).all()
    assert len(rows) == 1
    assert token not in str(rows)
    assert token.encode().hex() not in str(rows)


def test_a_new_password_hash_ends_every_session(
    client: TestClient, new_client: Callable[[], TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client)
    cookies = {"taskflow_admin": client.cookies["taskflow_admin"]}
    same = new_client()
    same.cookies.update(cookies)
    assert same.get(URL).status_code == 200  # a restart alone does not

    for other in (str(PasswordHash.create(PASSWORD, n=2)), ""):
        monkeypatch.setenv("TASKFLOW_ADMIN_PASSWORD_HASH", other)
        changed = new_client()
        changed.cookies.update(cookies)
        assert changed.get(URL).status_code == 401


def test_sessions_expire(client: TestClient, engine: Engine) -> None:
    sign_in(client)
    with engine.begin() as connection:
        left = connection.scalar(text("SELECT expires_at - created_at FROM admin_sessions"))
        connection.execute(text("UPDATE admin_sessions SET expires_at = now()"))
    assert left.total_seconds() == 12 * 3600
    assert client.get(URL).status_code == 401
    sign_in(client)  # also deletes the old one
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM admin_sessions")) == 1


def test_wrong_passwords_sent_together_are_hardly_checked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = []
    matches = PasswordHash.matches

    def counting(self: PasswordHash, password: str) -> bool:
        checked.append(password)
        return matches(self, password)

    monkeypatch.setattr(PasswordHash, "matches", counting)
    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(lambda _: sign_in(client, "wrong").status_code, range(20)))
    assert set(answers) == {401, 429}
    assert answers.count(401) == len(checked) <= 5
    assert sign_in(client).status_code == 429  # even with the right password


def test_success_clears_the_count(client: TestClient) -> None:
    for _ in range(2):
        assert [sign_in(client, "wrong").status_code for _ in range(4)] == [401] * 4
        assert sign_in(client).status_code == 201


def test_only_one_password_is_checked_at_a_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy = Lock()
    busy.acquire()
    monkeypatch.setattr("taskflow.api.admin.session._checking", busy)
    assert sign_in(client).status_code == 429
    busy.release()
    assert sign_in(client).status_code == 201


def test_without_the_counter_nobody_can_sign_in(client: TestClient, engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE login_throttle RENAME TO away"))
    try:
        refused = sign_in(client)
    finally:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE away RENAME TO login_throttle"))
    assert refused.status_code == 500
    assert "Set-Cookie" not in refused.headers
    assert sign_in(client).status_code == 201


@pytest.mark.parametrize("value", ["", "hunter2-in-plain-text"])
def test_without_a_usable_hash_only_sign_in_is_off(
    new_client: Callable[[], TestClient],
    monkeypatch: pytest.MonkeyPatch,
    output: io.StringIO,
    value: str,
) -> None:
    monkeypatch.setenv("TASKFLOW_ADMIN_PASSWORD_HASH", value)
    client = new_client()
    refused = sign_in(client, value or PASSWORD)
    assert refused.status_code == 503
    assert "TASKFLOW_ADMIN_PASSWORD_HASH" in refused.json()["error"]["message"]
    assert client.get("/readyz").status_code == 200
    if value:
        assert "is not a hash" in output.getvalue()
        assert value not in output.getvalue()


@pytest.mark.parametrize(
    "origin", [{}, {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ""}]
)
def test_other_sites_can_neither_sign_in_nor_use_up_attempts(
    client: TestClient, engine: Engine, origin: dict[str, str]
) -> None:
    refused = client.post(URL, json={"password": PASSWORD}, headers=origin)
    assert refused.status_code == 403
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM login_throttle")) == 0


def test_changing_requests_need_the_origin_and_the_token(client: TestClient) -> None:
    token = {"X-CSRF-Token": sign_in(client).json()["csrf_token"]}
    for headers in (
        {},
        ORIGIN,
        token,
        {**token, "Origin": "https://evil.example"},
        {**ORIGIN, "X-CSRF-Token": "wrong"},
        {**ORIGIN, "X-CSRF-Token": ""},
    ):
        assert client.delete(URL, headers=headers).status_code == 403
    assert client.get(URL).status_code == 200  # still signed in
    assert client.delete(URL, headers={**ORIGIN, **token}).status_code == 204


def test_every_admin_route_but_sign_in_and_the_demo_needs_a_session(
    client: TestClient, new_app: Callable[[], dict[str, str]]
) -> None:
    """Reads the routes from the app, so that a new one cannot be forgotten."""
    routes = [
        (method, path)
        for path, methods in client.get("/openapi.json").json()["paths"].items()
        for method in methods
        if path.startswith("/api/admin/")
        and (method, path) not in (("post", URL), ("get", f"{URL}/demo"), ("post", f"{URL}/demo"))
    ]
    assert ("delete", URL) in routes
    for method, path in routes:
        answer = client.request(method, path, headers={**ORIGIN, **new_app()})
        assert answer.status_code == 401, (method, path)


@pytest.mark.parametrize("body", [{}, {"password": "x" * 1025}, {"password": 7}])
def test_bad_bodies_are_refused_without_repeating_them(
    client: TestClient, body: dict[str, Any]
) -> None:
    refused = client.post(URL, json=body, headers=ORIGIN)
    assert refused.status_code == 422
    assert "xxx" not in refused.text


def test_a_password_that_is_not_valid_text_is_refused(client: TestClient) -> None:
    headers = {**ORIGIN, "Content-Type": "application/json"}
    refused = client.post(URL, content=rb'{"password": "\ud800"}', headers=headers)
    assert refused.status_code == 401


type RunApi = Callable[..., AbstractContextManager[tuple[str, Path]]]


def test_a_made_up_forwarded_address_does_not_help(run_api: RunApi) -> None:
    with run_api() as (base, _):
        answers = [
            httpx2.post(
                base + URL,
                json={"password": "wrong"},
                headers={**ORIGIN, "X-Forwarded-For": f"10.0.0.{number}"},
            ).status_code
            for number in range(7)
        ]
    assert answers == [401] * 5 + [429] * 2


def test_addresses_from_a_trusted_proxy_count_separately(run_api: RunApi, engine: Engine) -> None:
    with run_api(TASKFLOW_TRUSTED_PROXIES="127.0.0.1") as (base, _):
        for number in range(7):
            answer = httpx2.post(
                base + URL,
                json={"password": "wrong"},
                headers={**ORIGIN, "X-Forwarded-For": f"10.0.0.{number}"},
            )
            assert answer.status_code == 401
    with engine.connect() as connection:
        keys = connection.scalars(text("SELECT key FROM login_throttle")).all()
    assert set(keys) == {"overall", *(f"address:10.0.0.{number}" for number in range(7))}


def test_no_secret_reaches_the_log_of_a_real_server(run_api: RunApi) -> None:
    with run_api() as (base, log):
        httpx2.post(base + URL, json={"password": "wrong-secret"}, headers=ORIGIN)
        started = httpx2.post(base + URL, json={"password": PASSWORD}, headers=ORIGIN)
        token = started.cookies["taskflow_admin"]
        csrf_token = started.json()["csrf_token"]
        headers = {**ORIGIN, "Cookie": f"taskflow_admin={token}"}
        assert httpx2.get(base + URL, headers=headers).status_code == 200
        assert httpx2.delete(base + URL, headers=headers).status_code == 403
        headers["X-CSRF-Token"] = csrf_token
        assert httpx2.delete(base + URL, headers=headers).status_code == 204
    output = log.read_text()
    messages = [json.loads(line)["message"] for line in output.splitlines()]
    assert {"Wrong admin password", "Admin signed in"} <= set(messages)
    for secret in ("wrong-secret", PASSWORD, token, csrf_token, HASH.key.hex()):
        assert secret not in output
