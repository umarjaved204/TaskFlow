import pytest

from taskflow.domain.names import clean_application_name, parse_queues


@pytest.mark.parametrize(
    ("value", "queues"),
    [
        ("", []),
        ("  ", []),
        ("shop/emails", [("shop", "emails")]),
        (" shop/emails , My Shop/a-b_1,shop/emails", [("shop", "emails"), ("My Shop", "a-b_1")]),
    ],
)
def test_queues_are_read_as_pairs(value: str, queues: list[tuple[str, str]]) -> None:
    assert parse_queues(value) == queues


@pytest.mark.parametrize(
    "value",
    # The last two name a queue of an older application, called "a,b" or "a/b".
    [",", "shop/emails,", "emails", "/emails", "shop/", "shop/*", "shop/Emails", "a,b/q", "a/b/q"],
)
def test_a_badly_written_queue_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="is not an application and a queue"):
        parse_queues(value)


@pytest.mark.parametrize("name", ["a,b", "a/b"])
def test_new_applications_cannot_make_the_setting_ambiguous(name: str) -> None:
    with pytest.raises(ValueError, match="comma or a slash"):
        clean_application_name(name)
