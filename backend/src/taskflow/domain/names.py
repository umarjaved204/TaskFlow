def clean_name(value: str) -> str:
    """The name of an application or a key, without the spaces around it."""
    value = value.strip()
    if not 1 <= len(value) <= 100 or not value.isprintable():
        raise ValueError("must be 1 to 100 printable characters")
    return value
