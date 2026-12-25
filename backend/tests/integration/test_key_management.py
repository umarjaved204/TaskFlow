from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taskflow.db.models import ApiKey, Application, AuditRecord
from taskflow.services.api_keys import authenticate, create_key, list_keys, revoke_key
from taskflow.services.applications import create_application
from taskflow.services.errors import ConflictError, NotFoundError


def new_app(engine: Engine) -> str:
    name = f"app-{uuid4()}"
    with Session(engine) as session, session.begin():
        create_application(session, name, actor="test")
    return name


def new_key(engine: Engine, application: str, expires_at: datetime | None = None) -> str:
    with Session(engine) as session, session.begin():
        return create_key(session, application, "k", expires_at=expires_at, actor="test")


def works(engine: Engine, key: str) -> bool:
    with Session(engine) as session:
        return authenticate(session, key) is not None


def audit(engine: Engine, target: str) -> list[tuple[str, str]]:
    with Session(engine) as session:
        records = session.scalars(
            select(AuditRecord).where(AuditRecord.target == target).order_by(AuditRecord.id)
        )
        return [(record.actor, record.action) for record in records]


def test_a_created_key_works_until_it_is_revoked(engine: Engine) -> None:
    key = new_key(engine, new_app(engine))
    prefix = key[3:15]
    assert works(engine, key)
    with Session(engine) as session, session.begin():
        revoke_key(session, prefix, actor="test")
    assert not works(engine, key)
    assert audit(engine, f"api_key:{prefix}") == [
        ("test", "api_key.create"),
        ("test", "api_key.revoke"),
    ]


def test_expiry_is_applied(engine: Engine) -> None:
    app, now = new_app(engine), datetime.now(UTC)
    assert works(engine, new_key(engine, app, expires_at=now + timedelta(hours=1)))
    assert not works(engine, new_key(engine, app, expires_at=now - timedelta(hours=1)))


def test_keys_are_listed_for_one_application_only(engine: Engine) -> None:
    app_a, app_b = new_app(engine), new_app(engine)
    keys = [new_key(engine, app_a), new_key(engine, app_a)]
    new_key(engine, app_b)
    with Session(engine) as session:
        assert [k.prefix for k in list_keys(session, app_a)] == [key[3:15] for key in keys]


def test_mistakes_are_refused(engine: Engine) -> None:
    app = new_app(engine)
    prefix = new_key(engine, app)[3:15]
    with Session(engine) as session, session.begin():
        revoke_key(session, prefix, actor="test")

    attempts: list[tuple[type[Exception], Callable[[Session], object]]] = [
        (ConflictError, lambda s: create_application(s, app, actor="test")),
        (NotFoundError, lambda s: create_key(s, "nope", "k", expires_at=None, actor="test")),
        (NotFoundError, lambda s: list_keys(s, "nope")),
        (NotFoundError, lambda s: revoke_key(s, "nope", actor="test")),
        (NotFoundError, lambda s: revoke_key(s, prefix, actor="test")),  # already revoked
    ]
    for expected, attempt in attempts:
        with pytest.raises(expected), Session(engine) as session, session.begin():
            attempt(session)
    assert len(audit(engine, f"api_key:{prefix}")) == 2


def test_a_change_is_undone_if_its_audit_record_cannot_be_written(engine: Engine) -> None:
    app = new_app(engine)
    key = new_key(engine, app)
    name = f"app-{uuid4()}"
    changes: list[Callable[[Session], object]] = [
        lambda s: create_application(s, name, actor="test"),
        lambda s: create_key(s, app, "second", expires_at=None, actor="test"),
        lambda s: revoke_key(s, key[3:15], actor="test"),
    ]
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE audit_log ADD CONSTRAINT blocked CHECK (false) NOT VALID")
        )
    try:
        for change in changes:
            with (
                pytest.raises(IntegrityError, match="blocked"),
                Session(engine) as session,
                session.begin(),
            ):
                change(session)
    finally:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE audit_log DROP CONSTRAINT blocked"))

    with Session(engine) as session:
        assert session.scalar(select(Application).where(Application.name == name)) is None
        assert [k.name for k in list_keys(session, app)] == ["k"]
    assert works(engine, key)


def test_the_audit_log_never_holds_a_secret(engine: Engine) -> None:
    key = new_key(engine, new_app(engine))
    with Session(engine) as session:
        stored = session.scalar(select(ApiKey).where(ApiKey.prefix == key[3:15]))
        assert stored is not None
        everything = " ".join(session.scalars(text("SELECT audit_log::text FROM audit_log")))
    assert key[3:15] in everything
    assert key[16:] not in everything
    assert stored.secret_hash.hex() not in everything
