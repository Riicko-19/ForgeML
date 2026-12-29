"""What every API schema shares: strictness, paging, and idempotency keys."""

from __future__ import annotations

import base64
import binascii
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from forgeml.core.errors import AppError, ErrorCategory

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
IdempotencyKey = Annotated[str, Field(min_length=1, max_length=255)]
Cursor = Annotated[str, Field(min_length=1, max_length=256)]
PageLimit = Annotated[int, Field(ge=1, le=MAX_PAGE_SIZE)]


def encode_cursor(raw: str | None) -> str | None:
    """Make a keyset cursor opaque and URL-safe (docs 12).

    The repository's cursor is a timestamp and an id. Its raw form contains a
    `+` from the UTC offset, which a query string decodes as a space -- so
    pagination is simply broken unless it is encoded. Making it opaque is also
    what stops a client building one by hand and depending on our ordering keys.
    """

    if raw is None:
        return None
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(value: str | None) -> str | None:
    """Recover a keyset cursor, refusing anything we did not issue."""

    if value is None:
        return None
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8")
    except (binascii.Error, ValueError) as error:
        raise AppError(
            category=ErrorCategory.BAD_REQUEST,
            code="cursor_invalid",
            message="The supplied pagination cursor is not valid.",
        ) from error


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
