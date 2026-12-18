import uuid


def uuid7() -> uuid.UUID:
    """The one place the codebase takes entity IDs from (RFC 9562 version 7)."""
    return uuid.uuid7()
