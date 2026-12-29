"""What clients send and receive for packages (docs 12)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from forgeml.features.packages.domain.models import Package
from forgeml.features.packages.use_cases.upload_package import PackageDetail
from forgeml.shared.api.schemas import ErrorDetailResponse
from forgeml.shared.api.wire import WireModel

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class PackageResource(WireModel):
    """A package as clients see it (docs 12)."""

    id: UUID
    sha256: Sha256
    filename: str
    size_bytes: int
    manifest_version: int | None
    validation_state: Literal["draft", "validating", "validated", "rejected"]
    validation_findings: tuple[ErrorDetailResponse, ...] | None = None
    manifest: dict[str, Any] | None = None
    created_at: datetime

    @classmethod
    def of(cls, detail: PackageDetail) -> PackageResource:
        package = detail.package
        findings = (
            tuple(
                ErrorDetailResponse(
                    code=item.code, message=item.message, path=item.path
                )
                for item in detail.validation.findings
            )
            if detail.validation is not None and detail.validation.findings
            else None
        )
        return cls(
            id=package.id,
            sha256=package.sha256,
            filename=package.filename,
            size_bytes=package.size_bytes,
            manifest_version=package.manifest_version,
            validation_state=package.state.value,
            validation_findings=findings,
            manifest=(
                package.manifest.model_dump(mode="json", by_alias=True)
                if package.manifest is not None
                else None
            ),
            created_at=package.created_at,
        )


class PackageSummary(WireModel):
    """A package in a list. The manifest and findings are read individually."""

    id: UUID
    sha256: Sha256
    filename: str
    size_bytes: int
    validation_state: Literal["draft", "validating", "validated", "rejected"]
    created_at: datetime

    @classmethod
    def of(cls, package: Package) -> PackageSummary:
        return cls(
            id=package.id,
            sha256=package.sha256,
            filename=package.filename,
            size_bytes=package.size_bytes,
            validation_state=package.state.value,
            created_at=package.created_at,
        )


class PackageListResponse(WireModel):
    """One page of packages, newest first."""

    items: tuple[PackageSummary, ...]
    next_cursor: str | None = None
