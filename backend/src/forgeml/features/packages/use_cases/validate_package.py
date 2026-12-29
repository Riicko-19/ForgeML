"""Validate a stored .forge artifact against the format version 1 contract."""

from __future__ import annotations

from dataclasses import replace

from forgeml.core.config import PackageLimits
from forgeml.features.packages.domain.analyzer import analyze
from forgeml.features.packages.domain.models import ArchiveUnreadable, PackageValidation
from forgeml.features.packages.domain.rules import (
    asset_checksum_findings,
    rejected_with,
    unreadable_archive,
    validate_package,
)
from forgeml.features.packages.interfaces.archive_reader import ArchiveReader
from forgeml.features.packages.interfaces.artifact_store import ArtifactStore


class PackageValidationService:
    """Runs archive validation over a stored artifact.

    Asset checksums are the only rule that needs member bytes, so they are
    verified after the archive is known to be structurally safe and the
    manifest is known to be valid. Nothing before that point reads content.
    """

    def __init__(
        self,
        store: ArtifactStore,
        reader: ArchiveReader,
        limits: PackageLimits,
    ) -> None:
        self._store = store
        self._reader = reader
        self._limits = limits

    def validate(self, sha256: str) -> PackageValidation:
        with self._store.open(sha256) as stream:
            try:
                inspection = self._reader.inspect(stream, self._limits)
            except ArchiveUnreadable:
                return unreadable_archive()

            validation = validate_package(inspection, self._limits)
            manifest = validation.manifest
            if manifest is None:
                return validation

            # The manifest is only set on a VALIDATED result, so this is where
            # the package first has a contract to analyze (docs 04, Module 4).
            # If an asset checksum fails below, rejected_with rebuilds a fresh
            # REJECTED record and the contract is dropped -- a rejected package
            # never carries one.
            validation = replace(validation, contract=analyze(manifest))

            expected = {
                asset.path: asset.sha256
                for asset in manifest.assets
                if asset.sha256 is not None
            }
            if not expected:
                return validation

            actual = self._reader.digest(stream, tuple(expected), self._limits)

        mismatched = asset_checksum_findings(expected, actual)
        if not mismatched:
            return validation
        return rejected_with(validation, mismatched)
