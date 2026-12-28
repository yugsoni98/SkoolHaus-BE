"""Time-ordered UUIDv7 ids: not guessable, and they index well."""

import uuid

import uuid_utils


def uuid7() -> uuid.UUID:
    return uuid.UUID(bytes=uuid_utils.uuid7().bytes)
