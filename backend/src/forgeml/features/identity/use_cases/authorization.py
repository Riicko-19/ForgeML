"""The authorization guard (ADR-019, ADR-027).

One function, called as the first statement of every use case that takes a
principal. It lives in the application layer because that is where ADR-019 put
the authorization boundary: the API layer decides *who is asking*, and the use
case decides *whether they may*.

The check needs no resource, so it runs before any repository is touched. That
is both cheaper and tighter than checking after a lookup -- a caller without
permission learns nothing about whether the thing they named exists.
"""

from __future__ import annotations

from forgeml.core.errors import AppError, ErrorCategory
from forgeml.features.identity.domain.models import Permission, Principal


def authorize(principal: Principal, permission: Permission) -> None:
    """Admit a principal holding `permission`, or raise 403.

    The refusal is honest about what was missing (ADR-027). Hiding it behind a
    404 would be misdirection that costs a real operator debugging time and buys
    nothing against an attacker who already holds a valid credential and can
    enumerate their own role from any successful call.
    """

    if principal.may(permission):
        return
    raise AppError(
        category=ErrorCategory.FORBIDDEN,
        code="permission_denied",
        message=f"this credential lacks the '{permission.value}' permission",
    )
