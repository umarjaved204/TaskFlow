import io
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from taskflow.api.app import create_app
from taskflow.api.auth import CurrentApplication, KeyRoute
from taskflow.db.models import ApiKey, Application
from taskflow.services.api_keys import generate_key

HOUR = timedelta(hours=1)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    app.router.route_class = KeyRoute

    @app.get("/whoami")
    def whoami(application_id: CurrentApplication) -> UUID:
        return application_id

    with TestClient(app) as client:
        yield client


def add_key(
    engine: Engine,
    *,
    expires_at: datetime | None = None,
    revoked_at: datetime | None = None,
    disabled_at: datetime | None = None,
) -> tuple[str, str]:
    """Create an application with one key. Return the key and the application's ID."""
    new = generate_key()
    with Session(engine) as session, session.begin():
        application = Application(name=f"app-{uuid4()}", disabled_at=disabled_at)
        session.add(application)
        session.flush()
        session.add(
            ApiKey(
                application_id=application.id,
                name="test",
                prefix=new.prefix,
                secret_hash=new.secret_hash,
                expires_at=expires_at,
                revoked_at=revoked_at,
            )
        )
        return new.key, str(application.id)


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_each_key_identifies_its_own_application(engine: Engine, client: TestClient) -> None:
    key_a, app_a = add_key(engine)
    key_b, app_b = add_key(engine, expires_at=datetime.now(UTC) + HOUR)
    assert client.get("/whoami", headers=bearer(key_a)).json() == app_a
    assert client.get("/whoami", headers=bearer(key_b)).json() == app_b


def test_a_client_cannot_choose_another_application(engine: Engine, client: TestClient) -> None:
    key_a, app_a = add_key(engine)
    _, app_b = add_key(engine)
    response = client.get(
        "/whoami",
        params={"application_id": app_b},
        headers={**bearer(key_a), "X-Application-ID": app_b},
    )
    assert response.json() == app_a


def test_every_unusable_key_gets_the_same_401(engine: Engine, client: TestClient) -> None:
    now = datetime.now(UTC)
    good, _ = add_key(engine)
    other, _ = add_key(engine)
    prefix, secret = good[:16], good[16:]
    rejected = {
        "no header": {},
        "not a bearer token": {"Authorization": f"Basic {good}"},
        "empty": {"Authorization": "Bearer "},
        "malformed": bearer("tf_nonsense"),
        "unknown prefix": bearer(generate_key().key),
        "wrong secret": bearer(prefix + ("B" if secret[0] == "A" else "A") + secret[1:]),
        "another key's secret": bearer(prefix + other[16:]),
        "extra text": bearer(good + "x"),
        "expired": bearer(add_key(engine, expires_at=now - HOUR)[0]),
        "revoked": bearer(add_key(engine, revoked_at=now)[0]),
        "disabled application": bearer(add_key(engine, disabled_at=now)[0]),
    }
    responses = {case: client.get("/whoami", headers=h) for case, h in rejected.items()}
    seen = {
        case: (r.status_code, r.text, r.headers.get("WWW-Authenticate"))
        for case, r in responses.items()
    }
    expected = (401, '{"error":{"code":"unauthorized","message":"Invalid API key."}}', "Bearer")
    assert seen == dict.fromkeys(rejected, expected)
    assert client.get("/whoami", headers=bearer(good)).status_code == 200


def test_a_key_stops_working_as_soon_as_it_is_revoked(engine: Engine, client: TestClient) -> None:
    key, _ = add_key(engine)
    assert client.get("/whoami", headers=bearer(key)).status_code == 200
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE api_keys SET revoked_at = now() WHERE prefix = :p"), {"p": key[3:15]}
        )
    assert client.get("/whoami", headers=bearer(key)).status_code == 401


def test_the_database_holds_no_usable_key(engine: Engine, client: TestClient) -> None:
    key, _ = add_key(engine)
    prefix, secret = key[3:15], key[16:]
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT api_keys::text AS everything, secret_hash FROM api_keys WHERE prefix = :p"
            ),
            {"p": prefix},
        ).one()
    assert secret not in row.everything
    assert secret.encode() not in bytes(row.secret_hash)
    # Someone who copies the row still cannot sign in with what it holds.
    for stolen in (row.secret_hash.hex(), row.secret_hash.hex()[:43]):
        assert client.get("/whoami", headers=bearer(f"tf_{prefix}_{stolen}")).status_code == 401


def test_real_keys_stay_out_of_the_logs(
    engine: Engine, client: TestClient, output: io.StringIO
) -> None:
    good, _ = add_key(engine)
    revoked, _ = add_key(engine, revoked_at=datetime.now(UTC))
    assert client.get("/whoami", headers=bearer(good)).status_code == 200
    assert client.get("/whoami", headers=bearer(revoked)).status_code == 401
    assert output.getvalue().count("Request finished") == 2
    for key in (good, revoked):
        assert key[16:] not in output.getvalue()
