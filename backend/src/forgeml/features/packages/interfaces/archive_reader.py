"""Interface: reading a .forge archive without running its code.

Implemented by `adapters/zip_archive.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import BinaryIO, Protocol

from forgeml.core.config import PackageLimits
from forgeml.features.packages.domain.models import (
    ArchiveInspection,
)


class ArchiveReader(Protocol):
    """Reads .forge archive structure without importing or executing its content."""

    def inspect(self, stream: BinaryIO, limits: PackageLimits) -> ArchiveInspection:
        """Read member headers and the manifest document.

        Raises ArchiveUnreadable when the bytes are not a readable ZIP container.
        """

    def digest(
        self, stream: BinaryIO, paths: tuple[str, ...], limits: PackageLimits
    ) -> Mapping[str, str]:
        """Compute the SHA-256 of the named members, reading bounded bytes only."""

    def extract(
        self, stream: BinaryIO, destination: str, limits: PackageLimits
    ) -> None:
        """Extract the archive into a fresh, empty staging directory."""
