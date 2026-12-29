import io
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from taskflow.admin import main
from taskflow.domain.passwords import PasswordHash
from taskflow.services.api_keys import authenticate


@pytest.fixture
def app_name(capsys: pytest.CaptureFixture[str]) -> str:
    name = f"app-{uuid4()}"
    assert main(["create-app", name]) == 0
    capsys.readouterr()
    return name


def test_create_list_and_revoke(
    engine: Engine, app_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["create-key", app_name, "ci", "--expires-in-days", "90"]) == 0
    created = capsys.readouterr()
    key = created.out.strip()
    prefix, secret = key[3:15], key[16:]
    assert created.out == f"{key}\n"  # nothing else on stdout, so it can be piped
    with Session(engine) as session:
        assert authenticate(session, key) is not None

    assert main(["list-keys", app_name]) == 0
    listed = capsys.readouterr().out
    assert [line.split()[:2] for line in listed.splitlines()[1:]] == [[prefix, "active"]]
    assert f"{datetime.now(UTC) + timedelta(days=90):%Y-%m-%d}" in listed

    assert main(["revoke-key", prefix]) == 0
    assert main(["list-keys", app_name]) == 0
    after = capsys.readouterr().out
    assert [line.split()[:2] for line in after.splitlines()[1:]] == [[prefix, "revoked"]]
    with Session(engine) as session:
        assert authenticate(session, key) is None
        secret_hash = session.scalar(
            text("SELECT secret_hash FROM api_keys WHERE prefix = :p"), {"p": prefix}
        )

    for output in (listed, after):
        assert secret not in output
        assert bytes(secret_hash).hex() not in output
        assert repr(bytes(secret_hash)) not in output


def test_expired_keys_are_marked(
    engine: Engine, app_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["create-key", app_name, "old", "--expires-in-days", "1"])
    prefix = capsys.readouterr().out[3:15]
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE api_keys SET expires_at = now() - interval '1 day' WHERE prefix = :p"),
            {"p": prefix},
        )
    main(["list-keys", app_name])
    assert capsys.readouterr().out.splitlines()[1].split()[:2] == [prefix, "expired"]


def test_mistakes_exit_with_1_and_one_plain_line(
    app_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (
        ["create-app", app_name],
        ["create-key", "nope", "k"],
        ["list-keys", "nope"],
        ["disable-app", "nope"],
        ["enable-app", "nope"],
        ["revoke-key", "nope"],
    ):
        assert main(argv) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert len(output.err.splitlines()) == 1


@pytest.mark.parametrize(
    "argv",
    [
        ["create-app", "   "],
        ["create-app", "x" * 101],
        ["create-app", "two\nlines"],
        ["create-app", "a,b"],
        ["create-app", "a/b"],
        ["create-key", "app", "k", "--expires-in-days", "0"],
        ["create-key", "app", "k", "--expires-in-days", "99999999999"],
    ],
)
def test_bad_arguments_are_rejected_before_the_database(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2


def test_hash_password_reads_a_pipe_and_prints_only_the_hash(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TASKFLOW_DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/x")
    monkeypatch.setattr("sys.stdin", io.StringIO("a long password\r\n"))
    assert main(["hash-password"]) == 0
    output = capsys.readouterr()
    assert PasswordHash.parse(output.out.strip()).matches("a long password")
    assert "a long password" not in output.out + output.err


def test_hash_password_asks_twice(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    for answers, code in (
        (["a long password", "a long password"], 0),
        (["a long password", "a long passwork"], 1),
        (["too short", "too short"], 1),
    ):
        monkeypatch.setattr("getpass.getpass", Mock(side_effect=answers))
        assert main(["hash-password"]) == code
        assert bool(capsys.readouterr().out) is (code == 0)


def test_disable_and_enable(
    engine: Engine, app_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["create-key", app_name, "k"])
    key = capsys.readouterr().out.strip()
    # Repeating a command is harmless.
    for command, works in (("disable-app", False), ("disable-app", False), ("enable-app", True)):
        assert main([command, app_name]) == 0
        assert capsys.readouterr().out == ""
        with Session(engine) as session:
            assert (authenticate(session, key) is not None) is works
