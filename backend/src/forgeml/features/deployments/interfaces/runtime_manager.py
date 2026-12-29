"""Interface: building, starting, stopping and inspecting model containers.

The use cases speak in image references, container ids and health, never in
Docker terms. It is not part of the unit of work: no database transaction may
span a build, start or stop (docs 04). Implemented by
`adapters/docker_runtime.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from forgeml.features.deployments.domain.models import (
    ResourcePolicy,
)
from forgeml.features.operations.domain.models import OperationFailure
from forgeml.features.packages.domain.generator import GeneratedBuildContext


@dataclass(frozen=True, slots=True)
class BuiltImage:
    """A built runtime image, addressed provider-neutrally."""

    image_ref: str


@dataclass(frozen=True, slots=True)
class RunningContainer:
    """A started container and the internal endpoint it serves on."""

    container_id: str
    endpoint: str


@dataclass(frozen=True, slots=True)
class RuntimeStatus:
    """What an inspection can observe about one container (docs 11).

    An observation, never a command: docs 04 says a Docker observation cannot by
    itself promote a version to READY or ACTIVE.
    """

    present: bool
    running: bool
    healthy: bool
    #: Reserved for monitoring (Module 8). Parsed from Docker and recorded, but
    #: no lifecycle policy reads it yet -- a restart-loop signal needs somewhere
    #: to report to before it can mean anything.
    restart_count: int
    #: Where the runtime can be reached right now, or None if it has no address.
    #: Read fresh rather than stored, because Docker may reassign an address.
    endpoint: str | None = None


@dataclass(frozen=True, slots=True)
class ManagedRuntime:
    """A ForgeML-labelled runtime resource seen during reconciliation (ADR-004)."""

    container_id: str
    version_id: UUID | None
    status: RuntimeStatus


class RuntimeUnavailable(Exception):
    """Docker itself is unreachable. Retriable; the API maps this to 503."""


class RuntimeExecutionError(Exception):
    """A build or start genuinely failed. Terminal for the attempt.

    Carries a safe, classified failure the service records on the version and the
    operation (docs 04: FAILED with retained diagnosis, never a trace).
    """

    def __init__(self, failure: OperationFailure) -> None:
        super().__init__(failure.message)
        self.failure = failure


class RuntimeManager(Protocol):
    """Provider-neutral runtime primitives (docs 04). Labels/idempotency.

    Raises RuntimeUnavailable when Docker is unreachable and RuntimeExecutionError
    when the operation itself fails. Module 6 implements this against Docker;
    logs and usage sampling arrive with monitoring (Module 8).
    """

    def build(
        self,
        version_id: UUID,
        context: GeneratedBuildContext,
        artifact_sha256: str,
        policy: ResourcePolicy,
    ) -> BuiltImage:
        """Build the image for a version.

        The generated context supplies the Dockerfile, adapter, and requirements;
        the artifact checksum locates the package archive whose `src/` tree the
        Dockerfile copies in. The adapter (Module 6) resolves it through the
        artifact store, so this port stays free of storage paths.
        """

    def start(
        self, version_id: UUID, image: BuiltImage, policy: ResourcePolicy
    ) -> RunningContainer:
        """Start a container for a built image and wait for readiness."""

    def stop(self, container_id: str) -> None:
        """Stop and remove a container. Stopping an absent one is not an error."""

    def inspect(self, container_id: str) -> RuntimeStatus:
        """Observe one container's current state and health."""

    def reconcile(self) -> tuple[ManagedRuntime, ...]:
        """Enumerate ForgeML-labelled runtime resources and their status."""
