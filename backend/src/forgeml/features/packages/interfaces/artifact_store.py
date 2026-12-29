"""Interface: where uploaded .forge files are kept.

Callers never receive a filesystem path. An artifact is addressed by its SHA-256
(ADR-003). Implemented by `adapters/filesystem_artifact_store.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Protocol

from forgeml.core.config import PackageLimits


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    """An immutable, content-addressed archive held by the artifact store."""

    sha256: str
    size_bytes: int
    uri: str


class ArtifactStore(Protocol):
    """Streaming, content-addressed, atomically written artifact storage."""

    def put(self, stream: BinaryIO, limits: PackageLimits) -> StoredArtifact:
        """Store the stream, returning its identity. Writing the same bytes twice
        is idempotent, and a failed write leaves no artifact behind."""

    def open(self, sha256: str) -> BinaryIO:
        """Open a stored artifact for reading."""

    def delete(self, sha256: str) -> None:
        """Delete a stored artifact. Deleting an absent artifact is not an error.

        Nothing calls this yet. It is the primitive ADR-012's retention and
        disk-pressure policy needs, and that policy belongs to Module 10 --
        artifacts currently accumulate without bound.
        """
