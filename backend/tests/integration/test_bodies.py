"""When the API reads a request body, and how much of it."""

import asyncio
import json
import socket
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from redis import Redis

from taskflow.api import auth, body_limit
from taskflow.api.admin import auth as admin_auth
from taskflow.api.body_limit import MAX_BODY_BYTES
from taskflow.domain.json_values import MAX_BYTES
from taskflow.domain.passwords import PasswordHash

type Headers = dict[str, str]

URL = "/api/v1/jobs"
SIGN_IN = "/api/admin/v1/session"
JSON = {"Content-Type": "application/json"}
ORIGIN = {"Origin": "http://localhost:8000"}


@pytest.fixture
def app(client: TestClient, new_app: Callable[[], Headers]) -> Headers:
    headers = new_app()
    assert client.post("/api/v1/queues", headers=headers, json={"name": "q"}).status_code == 201
    return {**headers, **JSON}


def test_no_route_reads_the_body_of_a_stranger(client: TestClient) -> None:
    """Reads the routes from the app. A body that was read would be a 422, because it is broken."""
    routes = [
        (method, path)
        for path, methods in client.get("/openapi.json").json()["paths"].items()
        for method, route in methods.items()
        if "requestBody" in route
    ]
    assert len(routes) >= 7
    for method, path in routes:
        answer = client.request(method, path, headers=JSON, content=b"{broken")
        assert answer.status_code == (403 if path == SIGN_IN else 401), (method, path)


async def _call(app: Any, path: str, headers: Headers, receive: Any) -> int:
    """Send a request whose body arrives as receive() says. Return the status of the answer."""
    statuses: list[int] = []

    async def receive_until_answered() -> Any:
        return {"type": "http.disconnect"} if statuses else await receive()

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    await app(scope, receive_until_answered, send)
    [status] = statuses
    return int(status)


def endless(size: int) -> tuple[Callable[[], Awaitable[Any]], list[int]]:
    """A body without an end, and the sizes of the pieces that were read."""
    read: list[int] = []

    async def receive() -> Any:
        read.append(size)
        return {"type": "http.request", "body": b" " * size, "more_body": True}

    return receive, read


@pytest.mark.parametrize(
    ("path", "limit"), [(URL, MAX_BODY_BYTES), (SIGN_IN, 16 * 1024)], ids=["job", "sign-in"]
)
def test_a_chunked_body_is_cut_off_at_the_limit(
    app: Headers, client: TestClient, path: str, limit: int
) -> None:
    receive, read = endless(1024)
    headers = {**app, **ORIGIN, "Transfer-Encoding": "chunked"}
    assert asyncio.run(_call(client.app, path, headers, receive)) == 413
    assert sum(read) == limit + 1024


def test_a_body_that_stops_arriving_is_given_up(
    app: Headers, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(body_limit, "BODY_SECONDS", 0.5)

    async def stalls() -> Any:
        if not started:
            started.append(time.monotonic())
            return {"type": "http.request", "body": b"[", "more_body": True}
        await asyncio.sleep(60)

    headers = {**app, "Content-Length": "9"}
    started: list[float] = []
    assert asyncio.run(asyncio.wait_for(_call(client.app, URL, headers, stalls), 10)) == 408
    assert time.monotonic() - started[0] < 5


def test_a_refused_upload_does_not_keep_its_connection(
    run_api: Callable[..., AbstractContextManager[tuple[str, Path]]],
) -> None:
    """Uvicorn alone never closes it once the client has sent more after the answer."""
    with run_api() as (base, _):
        address = urlsplit(base)
        with socket.create_connection((address.hostname, address.port or 0), timeout=10) as sender:
            sender.sendall(f"POST {URL} HTTP/1.1\r\nHost: x\r\nContent-Length: 9\r\n\r\n".encode())
            assert b" 401 " in sender.recv(1000)
            sender.sendall(b"some more")
            while sender.recv(1000):  # until the server closes it, or a TimeoutError
                pass


def test_the_rest_of_a_refused_upload_is_not_awaited_for_long(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(body_limit, "BODY_SECONDS", 0.5)
    sent: list[Any] = []

    async def stalls() -> Any:
        await asyncio.sleep(60)

    async def send(message: Any) -> None:
        sent.append((message["type"], message.get("more_body"), dict(message.get("headers", []))))

    scope = {"type": "http", "method": "POST", "path": URL, "query_string": b""}
    scope["headers"] = [(b"content-length", b"9")]
    app: Any = client.app
    asyncio.run(asyncio.wait_for(app(scope, stalls, send), 10))
    start, answer, end = sent
    assert start[2][b"connection"] == b"close"
    assert (answer[1], end[1]) == (True, False)  # the client has its answer before the wait


def forget_requests(redis: Redis) -> None:
    for key in redis.keys("taskflow:requests:*"):
        redis.delete(key)


def test_a_real_server_answers_strangers_and_senders_over_the_limit_before_the_body(
    run_api: Callable[..., AbstractContextManager[tuple[str, Path]]], app: Headers, redis: Redis
) -> None:
    def status(base: str, **headers: str) -> int:
        """Announce a megabyte and send none of it."""
        address = urlsplit(base)
        with socket.create_connection((address.hostname, address.port or 0), timeout=5) as sender:
            lines = {"Host": "x", **JSON, "Content-Length": "1000000", **headers}
            head = "".join(f"{name}: {value}\r\n" for name, value in lines.items())
            sender.sendall(f"POST {URL} HTTP/1.1\r\n{head}\r\n".encode())
            return int(sender.recv(100).split()[1])

    forget_requests(redis)
    with run_api(TASKFLOW_RATE_LIMIT_PER_MINUTE="1") as (base, _):
        assert status(base) == 401
        with pytest.raises(TimeoutError):  # this one is allowed, so its body is awaited
            status(base, Authorization=app["Authorization"])
        # Two, in case a new minute has just begun.
        answers = []
        for _ in range(2):
            try:
                answers.append(status(base, Authorization=app["Authorization"]))
            except TimeoutError:
                continue
        assert 429 in answers


def used(redis: Redis) -> int:
    return sum(int(redis.get(key) or 0) for key in redis.keys("taskflow:requests:*"))


def test_each_request_is_counted_once_by_the_size_of_its_body(
    client: TestClient, app: Headers, redis: Redis
) -> None:
    def cost(**request: Any) -> int:
        before = used(redis)
        client.request(**{"method": "POST", "url": URL, "headers": app, **request})
        return used(redis) - before

    def pieces() -> Any:
        yield b'{"queue": "q", "task": "t"}'

    # Pausing asks for both the application and the actor.
    assert cost(url="/api/v1/queues/q/pause") == 1
    assert cost(method="GET") == 1
    assert cost(content=b'{"queue": "q", "task": "t"}') == 1
    assert cost(content=b"{broken") == 1
    assert cost(content=b" " * 16 * 1024) == 2
    assert cost(content=b" " * MAX_BYTES) == 17
    assert cost(content=b" " * MAX_BODY_BYTES) == 65
    assert cost(content=b" " * 3 * MAX_BODY_BYTES) == 65
    assert cost(content=pieces()) == 65  # no length was announced, so any could follow


def test_a_large_body_fits_even_a_small_limit(
    client: TestClient, app: Headers, monkeypatch: pytest.MonkeyPatch, redis: Redis
) -> None:
    forget_requests(redis)
    monkeypatch.setattr(client.app.state.settings, "rate_limit_per_minute", 3)  # type: ignore[attr-defined]
    large = json.dumps({"queue": "q", "task": "t", "payload": "x" * 200_000}).encode()
    assert client.post(URL, headers=app, content=large).status_code == 201


def test_looking_up_the_caller_never_blocks_the_event_loop(
    client: TestClient, app: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_thread = []

    def watch(module: Any, name: str) -> None:
        real = getattr(module, name)

        def watched(*args: Any) -> Any:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                in_thread.append(name)
            return real(*args)

        monkeypatch.setattr(module, name, watched)

    watch(auth, "authenticate")
    watch(auth, "count_request")
    watch(admin_auth, "find_session")
    state: Any = client.app.state  # type: ignore[attr-defined]
    monkeypatch.setattr(state, "admin_password", PasswordHash.create("x", n=2))
    client.get(URL, headers=app)
    client.get(SIGN_IN, headers={"Cookie": "taskflow_admin=wrong"})
    assert in_thread == ["authenticate", "count_request", "find_session"]


@pytest.mark.parametrize(
    ("payload", "how"),
    [
        ("é" * (MAX_BYTES // 2 - 1), {"ensure_ascii": True}),  # each takes 6 bytes instead of 2
        ([0] * (MAX_BYTES // 2 - 1), {"indent": 2}),
    ],
    ids=["escaped", "pretty-printed"],
)
def test_the_largest_payload_may_take_much_more_room_on_the_wire(
    client: TestClient, app: Headers, payload: object, how: dict[str, Any]
) -> None:
    body = json.dumps({"queue": "q", "task": "t", "payload": payload}, **how).encode()
    assert 3 * MAX_BYTES < len(body) < MAX_BODY_BYTES
    created = client.post(URL, headers=app, content=body)
    assert created.status_code == 201, created.text[:200]
    assert created.json()["payload"] == payload


def test_admin_bodies_are_small(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client.app.state, "admin_password", None)  # type: ignore[attr-defined]
    headers = {**JSON, **ORIGIN}
    assert client.post(SIGN_IN, headers=headers, content=b" " * 16_385).status_code == 413
    longest = json.dumps({"password": "\U0001f600" * 1024}).encode()  # 12 bytes for each
    assert client.post(SIGN_IN, headers=headers, content=longest).status_code == 503  # it is off
