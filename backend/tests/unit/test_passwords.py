import pytest

from taskflow.domain.passwords import PasswordHash

CHEAP = PasswordHash.create("correct horse", n=2, p=1)


def test_only_the_right_password_matches_after_a_round_trip() -> None:
    stored = PasswordHash.parse(str(CHEAP))
    assert stored == CHEAP
    assert stored.matches("correct horse")
    for wrong in ("", "correct horse ", "Correct horse", "x" * 1024):
        assert not stored.matches(wrong)


def test_the_default_settings_fit_the_memory_limit() -> None:
    created = PasswordHash.create("pässwörd")
    assert (created.n, created.r, created.p) == (32768, 8, 3)
    assert PasswordHash.parse(str(created)).matches("pässwörd")


def test_the_text_is_safe_in_an_env_file() -> None:
    assert not set(str(CHEAP)) & set("$#'\" \\")


def test_the_same_password_gets_another_salt_and_fingerprint() -> None:
    other = PasswordHash.create("correct horse", n=2)
    assert other.key != CHEAP.key
    assert other.fingerprint() != CHEAP.fingerprint()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hunter2",
        "scrypt:2:8:1::",
        "bcrypt" + str(CHEAP).removeprefix("scrypt"),
        str(CHEAP).replace(":2:8:1:", ":3:8:1:"),  # n must be a power of 2
        str(CHEAP).replace(":2:8:1:", ":2:-8:1:"),
        str(CHEAP).replace(":2:8:1:", ":2:0:1:"),
        str(CHEAP).replace(":2:8:1:", f":{2**30}:8:1:"),  # more memory than allowed
        str(CHEAP).replace(":2:8:1:", f":{2**80}:8:1:"),
        str(CHEAP)[:-2],
        str(CHEAP) + ":",
    ],
)
def test_anything_else_is_a_value_error(text: str) -> None:
    with pytest.raises(ValueError):
        PasswordHash.parse(text)
