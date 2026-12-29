"""PostgreSQL implementation of `PackageCatalog`.

Two concurrent uploads of identical bytes both pass a "does it exist?" check, so
the unique index decides: the loser catches the violation and reads the winner's
row.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import literal, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from forgeml.features.packages.domain.models import (
    Package,
    PackageState,
    PackageValidation,
)
from forgeml.features.packages.interfaces.package_catalog import PackagePage
from forgeml.shared.database import mappers
from forgeml.shared.database.repository_helpers import (
    decode_cursor,
    encode_cursor,
    not_found,
)
from forgeml.shared.database.tables import (
    PackageRow,
    PackageValidationRow,
)


class SqlAlchemyPackageCatalog:
    """Package records backed by PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_or_create(
        self, sha256: str, filename: str, size_bytes: int, artifact_uri: str
    ) -> Package:
        existing = self._by_checksum(sha256)
        if existing is not None:
            return mappers.to_package(existing)

        row = PackageRow(
            id=uuid4(),
            sha256=sha256,
            filename=filename,
            size_bytes=size_bytes,
            manifest_version=None,
            state=PackageState.DRAFT.value,
            artifact_uri=artifact_uri,
        )
        try:
            with self._session.begin_nested():
                self._session.add(row)
        except IntegrityError:
            # Another transaction inserted the same checksum between our read
            # and our write. The unique index arbitrated; read the winner.
            winner = self._by_checksum(sha256)
            if winner is None:  # pragma: no cover - unreachable under the index
                raise
            return mappers.to_package(winner)
        return mappers.to_package(row)

    def find_by_id(self, package_id: UUID) -> Package | None:
        row = self._session.get(PackageRow, package_id)
        return mappers.to_package(row) if row else None

    def find_by_checksum(self, sha256: str) -> Package | None:
        row = self._by_checksum(sha256)
        return mappers.to_package(row) if row else None

    def save_validation(self, package_id: UUID, validation: PackageValidation) -> None:
        package = self._session.get(PackageRow, package_id)
        if package is None:
            raise not_found("package")

        findings = [mappers.finding_to_json(item) for item in validation.findings]
        manifest = mappers.manifest_to_json(validation.manifest)
        contract = mappers.contract_to_json(validation.contract)

        existing = self._session.execute(
            select(PackageValidationRow).where(
                PackageValidationRow.package_id == package_id,
                PackageValidationRow.validator_version == validation.validator_version,
            )
        ).scalar_one_or_none()

        if existing is None:
            self._session.add(
                PackageValidationRow(
                    id=uuid4(),
                    package_id=package_id,
                    validator_version=validation.validator_version,
                    state=validation.state.value,
                    findings=findings,
                    manifest=manifest,
                    contract=contract,
                )
            )
        else:
            # Re-running the same validator on the same package is idempotent:
            # it restates the verdict rather than accumulating history.
            existing.state = validation.state.value
            existing.findings = findings
            existing.manifest = manifest
            existing.contract = contract
            existing.completed_at = datetime.now(tz=UTC)

        package.state = PackageState.from_validation(validation.state).value
        package.manifest = manifest
        if validation.manifest is not None:
            # Only now has anything actually read the archive's format version.
            package.manifest_version = validation.manifest.forge_version
        self._session.flush()

    def list(self, limit: int, cursor: str | None = None) -> PackagePage:
        query = select(PackageRow).order_by(
            PackageRow.created_at.desc(), PackageRow.id.desc()
        )
        if cursor is not None:
            created_at, identifier = decode_cursor(cursor)
            # Row-value comparison, not two ANDed predicates: it is the only
            # form that keeps the keyset stable when two packages share a
            # created_at, and it matches the composite ORDER BY exactly.
            query = query.where(
                tuple_(PackageRow.created_at, PackageRow.id)
                < tuple_(literal(created_at), literal(identifier))
            )
        rows = list(self._session.execute(query.limit(limit + 1)).scalars())

        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = (
            encode_cursor(page[-1].created_at, page[-1].id) if has_more else None
        )
        return PackagePage(
            items=tuple(mappers.to_package(row) for row in page),
            next_cursor=next_cursor,
        )

    def findings_for(self, package_id: UUID) -> Sequence[PackageValidation]:
        rows = self._session.execute(
            select(PackageValidationRow)
            .where(PackageValidationRow.package_id == package_id)
            .order_by(PackageValidationRow.completed_at.desc())
        ).scalars()
        return [mappers.to_validation(row) for row in rows]

    def _by_checksum(self, sha256: str) -> PackageRow | None:
        return self._session.execute(
            select(PackageRow).where(PackageRow.sha256 == sha256)
        ).scalar_one_or_none()
