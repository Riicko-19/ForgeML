"""Interface: turning a presented credential into an identity.

Implemented by `ApiKeyVerifier` in `use_cases/api_keys.py`.
"""

from __future__ import annotations

from typing import Protocol

from forgeml.features.identity.domain.models import AuthenticationContext


class CredentialVerifier(Protocol):
    """Turns a presented credential into an authenticated identity, or nothing.

    Returns `None` for every failure -- unparseable, unknown, wrong, expired,
    revoked. The verifier does not distinguish them to its caller because the
    caller must not distinguish them to the client (ADR-025); the reason is
    logged where an operator can read it.
    """

    def verify(self, presented: str) -> AuthenticationContext | None:
        """Authenticate a presented credential."""
