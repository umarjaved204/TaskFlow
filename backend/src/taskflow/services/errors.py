class NotFoundError(Exception):
    """The named thing does not exist, or is not visible to the caller."""


class ConflictError(Exception):
    """The change clashes with something that already exists."""
