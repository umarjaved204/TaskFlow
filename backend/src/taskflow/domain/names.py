import re

# Of queues and schedules. Safe to use in a URL without escaping.
NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,62}$"


def clean_name(value: str) -> str:
    """The name of an application or a key, without the spaces around it."""
    value = value.strip()
    if not 1 <= len(value) <= 100 or not value.isprintable():
        raise ValueError("must be 1 to 100 printable characters")
    return value


def clean_application_name(value: str) -> str:
    """For new applications. Some from older versions have a name that this refuses."""
    if "," in value or "/" in value:
        raise ValueError("must not contain a comma or a slash")  # see parse_queues
    return clean_name(value)


def parse_queues(value: str) -> list[tuple[str, str]]:
    """Read "shop/emails,shop/reports" as pairs of an application's and a queue's name."""
    if not value.strip():
        return []
    queues = []
    for part in value.split(","):
        application, _, queue = part.strip().partition("/")
        # Not skipped if empty: a mistake must not turn into "every queue".
        if not application.strip() or not re.fullmatch(NAME_PATTERN, queue):
            raise ValueError(
                f"{part.strip()!r} is not an application and a queue, as in shop/emails"
            )
        queues.append((application.strip(), queue))
    return list(dict.fromkeys(queues))
