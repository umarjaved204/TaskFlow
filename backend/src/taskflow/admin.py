"""Commands for the person who runs TaskFlow: python -m taskflow.admin --help"""

import argparse
import getpass
import io
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taskflow.config import Settings
from taskflow.db.models import ApiKey
from taskflow.domain.names import clean_application_name, clean_name
from taskflow.domain.passwords import PasswordHash
from taskflow.services.api_keys import create_key, list_keys, revoke_key
from taskflow.services.applications import (
    create_application,
    disable_application,
    enable_application,
    find_application,
)
from taskflow.services.errors import ConflictError, NotFoundError

ACTOR = "cli"


def _name(clean: Callable[[str], str]) -> Callable[[str], str]:
    def convert(value: str) -> str:
        try:
            return clean(value)
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from None

    return convert


def _days(value: str) -> int:
    if not value.isdecimal() or not 1 <= int(value) <= 3650:
        raise argparse.ArgumentTypeError("must be a whole number from 1 to 3650")
    return int(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m taskflow.admin")
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("create-app", help="create an application")
    command.add_argument("name", type=_name(clean_application_name))

    for name, text in (
        ("disable-app", "refuse an application's keys and start none of its jobs"),
        ("enable-app", "let a disabled application carry on"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("name", help="the application's name")

    command = commands.add_parser("create-key", help="create an API key and print it once")
    command.add_argument("application", help="the application's name")
    command.add_argument(
        "name", type=_name(clean_name), help="a label, such as what will use the key"
    )
    command.add_argument("--expires-in-days", type=_days, metavar="DAYS")

    command = commands.add_parser("list-keys", help="list an application's keys, without secrets")
    command.add_argument("application", help="the application's name")

    command = commands.add_parser("revoke-key", help="stop a key from working, permanently")
    command.add_argument("prefix", help="the key's prefix, from list-keys")

    commands.add_parser("hash-password", help="turn the dashboard's password into a hash for .env")
    return parser


def _hash_password() -> int:
    if sys.stdin.isatty():
        password = getpass.getpass("New dashboard password: ")
        if getpass.getpass("Once more: ") != password:
            print("The two passwords differ.", file=sys.stderr)
            return 1
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    if not 12 <= len(password) <= 1024:
        print("The password must have 12 to 1024 characters.", file=sys.stderr)
        return 1
    print(PasswordHash.create(password))
    print("Set this as TASKFLOW_ADMIN_PASSWORD_HASH, then restart the API.", file=sys.stderr)
    return 0


def _describe(key: ApiKey, now: datetime) -> str:
    if key.revoked_at is not None:
        status = "revoked"
    elif key.expires_at is not None and key.expires_at <= now:
        status = "expired"
    else:
        status = "active"
    expires = f"{key.expires_at:%Y-%m-%d}" if key.expires_at else "never"
    return f"{key.prefix}  {status:<7}  {key.created_at:%Y-%m-%d}  {expires:<10}  {key.name}"


def _run(session: Session, args: argparse.Namespace) -> list[str]:
    match args.command:
        case "create-app":
            return [str(create_application(session, args.name, actor=ACTOR).id)]
        case "disable-app":
            disable_application(session, find_application(session, args.name), actor=ACTOR)
            return []
        case "enable-app":
            enable_application(session, find_application(session, args.name), actor=ACTOR)
            return []
        case "create-key":
            days = args.expires_in_days
            expires_at = datetime.now(UTC) + timedelta(days=days) if days else None
            key = create_key(
                session, args.application, args.name, expires_at=expires_at, actor=ACTOR
            )
            return [key]
        case "list-keys":
            now = datetime.now(UTC)
            header = f"{'PREFIX':<12}  {'STATUS':<7}  {'CREATED':<10}  {'EXPIRES':<10}  NAME"
            keys = reversed(list_keys(session, args.application))  # oldest first
            return [header, *(_describe(key, now) for key in keys)]
        case _:
            revoke_key(session, args.prefix, actor=ACTOR)
            return []


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "hash-password":  # needs no database
        return _hash_password()
    engine = create_engine(Settings().database_url.get_secret_value(), hide_parameters=True)
    try:
        with Session(engine) as session, session.begin():
            lines = _run(session, args)
    except (ConflictError, NotFoundError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    # Only after the commit, so a key that was printed always works.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")  # names may not fit the console encoding
    for line in lines:
        print(line)
    if args.command == "create-key":
        print("Store this key now. It cannot be shown again.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
