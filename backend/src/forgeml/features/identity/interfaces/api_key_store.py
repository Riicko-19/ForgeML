"""Interface: the saved record of API keys.

Implemented by `adapters/repository.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from forgeml.features.identity.domain.models import ApiKey


class ApiKeyStore(Protocol):
    """Durable API-key records.

    Note what is absent: no method returns a secret, because no secret is
    stored. `create` takes an already-hashed verifier, so the plaintext never
    reaches persistence in any code path.
    """

    def find_by_key_id(self, key_id: str) -> ApiKey | None:
        """Read one key by its public lookup handle."""

    def create(self, key: ApiKey) -> None:
        """Persist a new key record. A duplicate key_id raises CONFLICT."""

    def list(self) -> Sequence[ApiKey]:
        """Read every key, newest first. Secrets are not recoverable."""

    def revoke(self, key_id: str, revoked_at: datetime) -> bool:
        """Revoke a key. Returns False when no such key exists.

        Revoking an already-revoked key leaves the original timestamp: the first
        revocation is the one that mattered, and overwriting it would corrupt
        the incident timeline it exists to record.
        """

    def touch_last_used(self, key_id: UUID, used_at: datetime) -> None:
        """Record that a key authenticated a request.

        Written outside the request's own transaction so authentication never
        contends with the work it authorized. A lost write here costs a slightly
        stale timestamp, which is the right thing to trade for not putting a
        write on every read path.
        """
