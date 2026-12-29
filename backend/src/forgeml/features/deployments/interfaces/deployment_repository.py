"""Interface: the saved record of deployments and their versions.

Implemented by `adapters/repository.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from forgeml.features.deployments.domain.models import (
    Deployment,
    DeploymentVersion,
    DesiredState,
)


@dataclass(frozen=True, slots=True)
class DeploymentPage:
    """One page of deployments, newest first."""

    items: tuple[Deployment, ...]
    next_cursor: str | None


class DeploymentRepository(Protocol):
    """Durable deployment and version records with a transactional lock."""

    def create_deployment(self, name: str, desired_state: DesiredState) -> Deployment:
        """Create a named deployment. A duplicate name raises CONFLICT (docs 12)."""

    def find_deployment(self, deployment_id: UUID) -> Deployment | None:
        """Read one deployment by id."""

    def find_deployment_by_name(self, name: str) -> Deployment | None:
        """Read one deployment by its immutable name."""

    def list_deployments(self, limit: int, cursor: str | None = None) -> DeploymentPage:
        """List deployments newest first, bounded by limit."""

    def lock_deployment(self, deployment_id: UUID) -> Deployment | None:
        """Lock a deployment for update (the activation lock, docs 04).

        Frozen by Module 5 ahead of its consumer; Module 7's activation and
        stop-of-active both take this lock to swap the route atomically.
        """

    def save_deployment(self, deployment: Deployment) -> None:
        """Persist changes to a deployment (desired state, active version)."""

    def add_version(self, version: DeploymentVersion) -> None:
        """Persist a new immutable version attempt."""

    def find_version(self, version_id: UUID) -> DeploymentVersion | None:
        """Read one version by id."""

    def list_versions(self, deployment_id: UUID) -> tuple[DeploymentVersion, ...]:
        """Read a deployment's versions, newest attempt first.

        No HTTP route exposes this yet. ADR-020 defers
        `GET /v1/deployments/{id}/versions` to the authentication module so the
        endpoint arrives authorized rather than being retrofitted.
        """

    def list_live_versions(self) -> tuple[DeploymentVersion, ...]:
        """Every READY or ACTIVE version: each one should have a container."""

    def save_version(self, version: DeploymentVersion) -> None:
        """Persist a version's lifecycle transition."""

    def next_attempt(self, deployment_id: UUID, package_id: UUID) -> int:
        """The next monotonic attempt number for this deployment and package."""
