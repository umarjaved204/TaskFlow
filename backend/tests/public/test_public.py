"""Tests of the setup for a public server, on a stack of its own that is removed at the end."""

import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import time
from collections.abc import Iterator
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any

import pytest
from httpx2 import Client

from taskflow.domain.passwords import PasswordHash

ROOT = Path(__file__).parents[3]
PROJECT = "taskflow-public"
FILES = ("docker-compose.yml", "docker-compose.prod.yml")
ORIGIN = "https://localhost"  # for this name, Caddy makes a certificate by itself
ADMIN = "/api/admin/v1"
CADDY = "172.30.80.2"

INVENTED = "203.0.113."


class Stack:
    def __init__(self) -> None:
        self.env = {
            **os.environ,
            "COMPOSE_DISABLE_ENV_FILE": "1",
            "TASKFLOW_DOMAIN": "localhost",
            "TASKFLOW_DEMO": "true",
            "TASKFLOW_ADMIN_PASSWORD_HASH": str(PasswordHash.create(secrets.token_hex(16))),
            "REDIS_PASSWORD": secrets.token_hex(16),
            **{
                f"POSTGRES_{role}PASSWORD": secrets.token_hex(16)
                for role in ("", "OWNER_", "APP_", "WORKER_")
            },
        }

    def compose(self, *args: str, files: tuple[str, ...] = FILES) -> str:
        command = ["docker", "compose", "--project-name", PROJECT]
        for file in files:
            command += ["--file", file]
        done = subprocess.run(  # noqa: S603
            [*command, *args], cwd=ROOT, env=self.env, capture_output=True, encoding="utf-8"
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def run(self, *args: str) -> str:
        return self.compose(*args, files=(*FILES, "backend/tests/public/compose.yml"))


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    stack = Stack()
    assert not stack.run("ps", "--all", "--quiet"), (
        f"To remove an earlier run: docker compose --project-name {PROJECT} down --volumes"
    )
    try:
        stack.run("build", "api")  # one image for all of them
        stack.run("up", "--detach", "--wait")
        admin = ("exec", "-T", "api", "python", "-m", "taskflow.admin")
        stack.run(*admin, "create-app", "demo")
        # The sample jobs need a key, so they can only start now.
        stack.env["TASKFLOW_DEMO_KEY"] = stack.run(*admin, "create-key", "demo", "demo")
        stack.env["COMPOSE_PROFILES"] = "demo"
        stack.run("up", "--detach", "--wait")
        yield stack
    finally:
        stack.env["COMPOSE_PROFILES"] = "demo"
        stack.run("down", "--volumes", "--remove-orphans", "--timeout", "5")


@pytest.fixture(scope="module")
def tls(stack: Stack) -> ssl.SSLContext:
    """Trusts the certificate that this Caddy made, and no other."""
    root = "/data/caddy/pki/authorities/local/root.crt"
    return ssl.create_default_context(cadata=stack.run("exec", "-T", "caddy", "cat", root))


@pytest.fixture
def visitor(tls: ssl.SSLContext) -> Iterator[Client]:
    with Client(base_url=ORIGIN, verify=tls, headers={"Origin": ORIGIN}, timeout=30) as client:
        yield client


def get(tls: ssl.SSLContext, path: str) -> tuple[int, str, str]:
    """The status, content type and request ID. Sends the path exactly as it is written."""
    connection = HTTPSConnection("localhost", context=tls, timeout=30)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        kind, request_id = (response.getheader(h, "") for h in ("Content-Type", "X-Request-ID"))
        return response.status, kind, request_id
    finally:
        connection.close()


def test_the_configuration_publishes_only_caddy_and_limits_every_log() -> None:
    stack = Stack()
    config = json.loads(stack.compose("--profile", "demo", "config", "--format", "json"))
    services: dict[str, Any] = config["services"]
    published = {
        name: [(port["host_ip"], port["published"], port["protocol"]) for port in service["ports"]]
        for name, service in services.items()
        if service.get("ports")
    }
    assert published == {"caddy": [("0.0.0.0", "80", "tcp"), ("0.0.0.0", "443", "tcp")]}  # noqa: S104
    for name, service in services.items():
        assert service["logging"]["options"] == {"max-size": "10m", "max-file": "5"}, name
        assert service.get("network_mode") is None, name
    assert {name for name, service in services.items() if "public" in service["networks"]} == {
        *("api", "caddy")
    }
    assert list(services["caddy"]["networks"]) == ["public"]
    assert services["api"]["environment"]["TASKFLOW_TRUSTED_PROXIES"] == CADDY


def test_only_caddy_has_open_ports_and_two_workers_run(stack: Stack) -> None:
    lines = stack.run("ps", "--format", "json").splitlines()
    containers = [json.loads(line) for line in lines]
    published = {
        (container["Service"], port["PublishedPort"])
        for container in containers
        for port in container["Publishers"] or []
        if port["PublishedPort"]
    }
    assert published == {("caddy", 80), ("caddy", 443)}
    assert [container["Service"] for container in containers].count("worker") == 2


@pytest.mark.parametrize(
    "path",
    [
        *("/api", "/api/", "/api/v1", "/api/v1/jobs", "/API/V1/jobs", "/api/v2/jobs"),
        *("/api%2Fv1/jobs", "/api%2fv1%2fjobs", "/%61pi/v1/jobs", "//api/v1/jobs", "/api//v1/jobs"),
        *("/./api/v1/jobs", "/x/../api/v1/jobs", "/api/admin/v1/../../v1/jobs"),
        *("/api/admin/v1/..%2F..%2Fv1/jobs", "/api/admin/v2/x", "/api/admin"),
        *("/docs", "/docs/", "/docs.html", "/DOCS.html", "/%64ocs", "//docs"),
        *("/openapi.json", "/openapi%2Ejson", "/OpenAPI.json", "/openapi.json/"),
        *("/readyz", "/readyz/", "/%72eadyz"),
    ],
)
def test_caddy_itself_answers_404_for_what_visitors_do_not_need(
    tls: ssl.SSLContext, path: str
) -> None:
    status, _, request_id = get(tls, path)
    assert status == 404
    assert not request_id  # the API gives every answer one


def test_the_dashboard_works_through_https(visitor: Client) -> None:
    page = visitor.get("/")
    assert page.status_code == 200
    assert page.headers["Strict-Transport-Security"] == "max-age=31536000"
    assert "default-src" in page.headers["Content-Security-Policy"]
    script = page.text.split('src="', 1)[1].split('"', 1)[0]
    assert "javascript" in visitor.get(script).headers["Content-Type"]
    assert visitor.get("/jobs").text == page.text  # an address of a screen


def test_http_leads_to_https() -> None:
    with Client() as client:
        response = client.get("http://localhost/jobs")
    assert (response.status_code, response.headers["Location"]) == (308, f"{ORIGIN}/jobs")


def test_a_visitor_sees_sample_jobs_complete_and_can_change_nothing(visitor: Client) -> None:
    started = visitor.post(f"{ADMIN}/session/demo")
    assert started.status_code == 201
    [application] = visitor.get(f"{ADMIN}/applications").json()["items"]
    url = f"{ADMIN}/applications/{application['id']}"
    deadline = time.monotonic() + 60
    while not visitor.get(f"{url}/jobs", params={"status": "completed"}).json()["items"]:
        assert time.monotonic() < deadline, "no sample job completed"
        time.sleep(1)
    headers = {"X-CSRF-Token": started.json()["csrf_token"]}
    assert visitor.post(f"{url}/disable", headers=headers).status_code == 403
    assert visitor.get(f"{ADMIN}/audit").status_code == 403


@pytest.mark.parametrize("path", ["/session", "/session/demo"])
def test_another_origin_can_not_start_a_session(visitor: Client, path: str) -> None:
    for origin in ("https://evil.example", "http://localhost", "http://localhost:8000", "null"):
        response = visitor.post(
            f"{ADMIN}{path}", json={"password": "x"}, headers={"Origin": origin}
        )
        assert response.status_code == 403, origin


def test_caddy_refuses_a_large_body(visitor: Client) -> None:
    response = visitor.post(f"{ADMIN}/session", content=b"x" * (16 * 1024 + 1))
    assert response.status_code == 413


def test_caddy_cuts_off_slow_headers(tls: ssl.SSLContext) -> None:
    with (
        socket.create_connection(("localhost", 443), timeout=20) as plain,
        tls.wrap_socket(plain, server_hostname="localhost") as connection,
    ):
        connection.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n")
        started = time.monotonic()
        while connection.recv(4096):  # until the other side closes
            pass
        assert time.monotonic() - started < 15


def test_an_invented_address_avoids_no_limit(stack: Stack, visitor: Client) -> None:
    def sign_in(number: int) -> int:
        address = f"{INVENTED}{number}"
        headers = {"X-Forwarded-For": address, "X-Real-IP": address, "Forwarded": f"for={address}"}
        body = {"password": "wrong"}
        return visitor.post(f"{ADMIN}/session", json=body, headers=headers).status_code

    assert [sign_in(number) for number in range(6)] == [401] * 5 + [429]

    # Another container that asks the API directly is not believed either.
    code = (
        "import urllib.request as u; u.urlopen(u.Request("
        f"'http://api:8000{ADMIN}/session', b'{{\"password\": \"wrong\"}}',"
        f" {{'Origin': '{ORIGIN}', 'Content-Type': 'application/json',"
        f" 'X-Forwarded-For': '{INVENTED}99'}}))"
    )
    with pytest.raises(AssertionError, match="401"):
        stack.run("exec", "-T", "scheduler", "python", "-c", code)

    log = stack.run("logs", "--no-log-prefix", "api")
    addresses = [
        json.loads(line)["address"] for line in log.splitlines() if "Wrong admin password" in line
    ]
    assert len(addresses) == 6
    assert CADDY not in addresses  # the API sees who asked Caddy
    assert not any(address.startswith(INVENTED) for address in addresses)


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_backup_script_keeps_the_newest_seven(stack: Stack, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 9):
        (folder / f"taskflow-2020010{day}T030000Z.dump").write_text("old")
    files = [str(ROOT / file) for file in FILES]
    env = {
        **stack.env,
        "HOME": tmp_path.as_posix(),
        "COMPOSE_PROJECT_NAME": PROJECT,
        "COMPOSE_FILE": os.pathsep.join(files),
    }
    script = (ROOT / "deploy" / "backup.sh").as_posix()

    def back_up() -> subprocess.CompletedProcess[str]:
        return subprocess.run(["sh", script], env=env, capture_output=True, text=True)  # noqa: S603, S607

    done = back_up()
    assert done.returncode == 0, done.stderr
    kept = sorted(path.name for path in folder.glob("taskflow-*.dump"))
    assert len(kept) == 7
    assert kept[0] == "taskflow-20200103T030000Z.dump"
    latest = (folder / "latest.dump").read_bytes()
    assert latest == (folder / kept[-1]).read_bytes()
    assert latest.startswith(b"PGDMP")

    env["COMPOSE_PROJECT_NAME"] = "taskflow-nothing"  # Postgres is not running there
    assert back_up().returncode != 0
    assert sorted(path.name for path in folder.glob("taskflow-*.dump")) == kept
    assert (folder / "latest.dump").read_bytes() == latest
