from datetime import timedelta

from sqlalchemy import case, delete, func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from taskflow.db.models import LoginThrottle
from taskflow.services.errors import TooManyAttemptsError

WINDOW = timedelta(minutes=15)
ADDRESS_LIMIT = 5
OVERALL_LIMIT = 100
_OVERALL = "overall"


def _key(address: str) -> str:
    return f"address:{address[:100]}"


def count_attempt(session: Session, address: str) -> None:
    """Count one sign-in attempt, or raise TooManyAttemptsError if there were too many.

    Commit this before checking the password. Otherwise attempts sent together would not see each
    other. A refused attempt must roll back: it then uses up nothing, so one address cannot reach
    the overall limit alone.
    """
    # Always the address first, so that two attempts cannot deadlock.
    for key, limit in ((_key(address), ADDRESS_LIMIT), (_OVERALL, OVERALL_LIMIT)):
        is_over = LoginThrottle.window_started_at <= func.now() - WINDOW
        attempts = session.execute(
            insert(LoginThrottle)
            .values(key=key, attempts=1)
            .on_conflict_do_update(
                index_elements=[LoginThrottle.key],
                set_={
                    "attempts": case((is_over, 1), else_=LoginThrottle.attempts + 1),
                    "window_started_at": case(
                        (is_over, func.now()), else_=LoginThrottle.window_started_at
                    ),
                },
            )
            .returning(LoginThrottle.attempts)
        ).scalar_one()
        if attempts > limit:
            raise TooManyAttemptsError("Too many sign-in attempts. Try again in 15 minutes.")


def clear_attempts(session: Session, address: str) -> None:
    """Forget this address after a success, and any whose window is over."""
    session.execute(
        delete(LoginThrottle).where(
            LoginThrottle.key != _OVERALL,
            or_(
                LoginThrottle.key == _key(address),
                LoginThrottle.window_started_at <= func.now() - WINDOW,
            ),
        )
    )
