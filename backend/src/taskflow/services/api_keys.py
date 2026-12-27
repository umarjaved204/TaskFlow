import hashlib
import re
import secrets
from collections.abc import Sequence
from datetime import datetime
from hmac import compare_digest
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from taskflow.db.models import ApiKey, Application
from taskflow.services import audit
from taskflow.services.applications import find_application
from taskflow.services.errors import NotFoundError
from taskflow.services.paging import newest_first

# tf_<prefix>_<secret>. The prefix finds the row; only the secret proves anything.
_KEY = re.compile(r"tf_([0-9a-f]{12})_([A-Za-z0-9_-]{43})")


class NewKey(NamedTuple):
    key: str  # shown to the user once, never stored
    prefix: str
    secret_hash: bytes


def _hash(secret: str) -> bytes:
    # Plain SHA-256 is enough: the secret is 256 random bits, so it cannot be guessed offline.
    return hashlib.sha256(secret.encode()).digest()


class Caller(NamedTuple):
    application_id: UUID
    actor: str  # for the audit log


def generate_key() -> NewKey:
    prefix, secret = secrets.token_hex(6), secrets.token_urlsafe(32)
    return NewKey(f"tf_{prefix}_{secret}", prefix, _hash(secret))


def authenticate(session: Session, key: str) -> Caller | None:
    """Return the application that owns a usable key, or None for any other key."""
    match = _KEY.fullmatch(key)
    if match is None:
        return None
    prefix, secret = match.groups()
    row = session.execute(
        select(ApiKey.application_id, ApiKey.secret_hash)
        .join(Application)
        .where(
            ApiKey.prefix == prefix,
            ApiKey.revoked_at.is_(None),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > func.now()),
            Application.disabled_at.is_(None),
        )
    ).one_or_none()
    if row is None:
        return None
    application_id, secret_hash = row
    if not compare_digest(secret_hash, _hash(secret)):
        return None
    return Caller(application_id, f"api_key:{prefix}")


def create_key(
    session: Session, application: str, name: str, *, expires_at: datetime | None, actor: str
) -> str:
    """Return the full key. This is the only time it exists outside the caller's hands."""
    application_id = find_application(session, application)
    new = generate_key()
    session.add(
        ApiKey(
            application_id=application_id,
            name=name,
            prefix=new.prefix,
            secret_hash=new.secret_hash,
            expires_at=expires_at,
        )
    )
    audit.record(
        session,
        application_id,
        actor=actor,
        action="api_key.create",
        target=f"api_key:{new.prefix}",
    )
    return new.key


def list_keys(
    session: Session, application: str, *, before: UUID | None = None, limit: int | None = None
) -> Sequence[ApiKey]:
    """Newest first."""
    query = select(ApiKey).where(ApiKey.application_id == find_application(session, application))
    return session.scalars(newest_first(query, ApiKey.id, before, limit)).all()


def revoke_key(
    session: Session, prefix: str, *, actor: str, application_id: UUID | None = None
) -> None:
    """With an application_id, only a key of that application can be revoked."""
    revoke = (
        update(ApiKey)
        .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .returning(ApiKey.application_id)
    )
    if application_id is not None:
        revoke = revoke.where(ApiKey.application_id == application_id)
    owner = session.scalar(revoke)
    if owner is None:
        raise NotFoundError(f"There is no unrevoked key with prefix {prefix!r}.")
    audit.record(session, owner, actor=actor, action="api_key.revoke", target=f"api_key:{prefix}")
