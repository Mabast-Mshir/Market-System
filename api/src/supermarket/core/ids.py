import uuid


def uuid7() -> uuid.UUID:
    """The one place the codebase takes entity IDs from (RFC 9562 version 7)."""
    return uuid.uuid7()


def uuid7_ago(now: uuid.UUID, seconds: float) -> uuid.UUID:
    """A place among the ids made so long before `now` was: after those of the same
    millisecond."""
    milliseconds = max((now.int >> 80) - round(seconds * 1000), 0)
    low = uuid.uuid4().int & ((1 << 64) - 1)  # the variant, and random bits
    return uuid.UUID(int=milliseconds << 80 | 0x7FFF << 64 | low)
