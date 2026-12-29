"""Errors and paging cursors shared by the PostgreSQL repositories."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from forgeml.core.errors import AppError, ErrorCategory


def not_found(what: str) -> AppError:
    return AppError(
        category=ErrorCategory.NOT_FOUND,
        code=f"{what}not_found",
        message=f"the referenced {what.replace('_', ' ')} does not exist",
    )


def conflict(code: str, message: str) -> AppError:
    return AppError(category=ErrorCategory.CONFLICT, code=code, message=message)


def encode_cursor(created_at: datetime, identifier: UUID) -> str:
    return f"{created_at.isoformat()}|{identifier}"


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        timestamp, identifier = cursor.split("|", 1)
        return datetime.fromisoformat(timestamp), UUID(identifier)
    except ValueError as error:
        raise AppError(
            category=ErrorCategory.BAD_REQUEST,
            code="cursor_invalid",
            message="the supplied pagination cursor is not valid",
        ) from error
