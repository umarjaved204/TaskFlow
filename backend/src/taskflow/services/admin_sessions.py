import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from taskflow.db.models import AdminSession
from taskflow.domain.passwords import PasswordHash

LIFETIME = timedelta(hours=12)
DEMO_LIFETIME = timedelta(hours=1)


def _hash(token: str) -> bytes:
    # As for API keys, plain SHA-256 is enough for 256 random bits.
    return hashlib.sha256(token.encode()).digest()


def start_session(
    session: Session, password: PasswordHash, *, read_only: bool = False
) -> tuple[str, AdminSession]:
    """Return the token for the browser, which is stored nowhere else, and the new session."""
    session.execute(delete(AdminSession).where(AdminSession.expires_at <= func.now()))
    token = secrets.token_urlsafe(32)
    started = AdminSession(
        token_hash=_hash(token),
        csrf_token=secrets.token_urlsafe(32),
        password_fingerprint=password.fingerprint(),
        read_only=read_only,
        expires_at=func.now() + (DEMO_LIFETIME if read_only else LIFETIME),
    )
    session.add(started)
    session.flush()
    session.refresh(started)
    return token, started


def find_session(session: Session, token: str, password: PasswordHash) -> AdminSession | None:
    """Return the session if it is still valid under the password that is set now."""
    return session.scalar(
        select(AdminSession).where(
            AdminSession.token_hash == _hash(token),
            AdminSession.password_fingerprint == password.fingerprint(),
            AdminSession.expires_at > func.now(),
        )
    )


def end_session(session: Session, token_hash: bytes) -> None:
    session.execute(delete(AdminSession).where(AdminSession.token_hash == token_hash))
