"""Runtime reconciliation (docs 04/11; ADR-004).

Metadata holds desired state; Docker holds observed state. They drift -- a
container dies, an operator removes one by hand, a crash leaves a resource
behind. Reconciliation compares the two, in both directions, and records every
mismatch: containers the records do not explain, and records whose container is
gone.

It records and never repairs. Docs 11 forbids automatically deleting a runtime
resource the platform does not recognise: an unknown container is exactly as
likely to be someone else's as it is to be ForgeML's litter, and the audit trail
is the safe answer to both.
"""

from __future__ import annotations

from uuid import UUID

from forgeml.features.audit.domain.models import ActorType, AuditEvent
from forgeml.features.deployments.domain.models import DeploymentVersion, VersionState
from forgeml.features.deployments.interfaces.runtime_manager import (
    ManagedRuntime,
    RuntimeExecutionError,
    RuntimeManager,
    RuntimeUnavailable,
)
from forgeml.features.deployments.use_cases.support import (
    UNAVAILABLE,
    OperationAwareService,
    UnitOfWorkFactory,
)
from forgeml.features.identity.domain.models import Permission, Principal
from forgeml.features.identity.use_cases.authorization import authorize
from forgeml.features.operations.domain.models import Operation, OperationType

_LIVE = (VersionState.READY, VersionState.ACTIVE)


def _mismatch_reason(version: DeploymentVersion | None, healthy: bool) -> str | None:
    if version is None:
        return "unknown_runtime"
    if not healthy:
        return "unhealthy_runtime"
    return None


class ReconciliationService(OperationAwareService):
    """Compares runtime resources against records and records mismatches."""

    def __init__(
        self, unit_of_work: UnitOfWorkFactory, runtime: RuntimeManager
    ) -> None:
        super().__init__(unit_of_work)
        self._runtime = runtime

    def reconcile(
        self, idempotency_key: str, correlation_id: UUID, principal: Principal
    ) -> Operation:
        """Compare runtime resources against records and record mismatches.

        Authorization uses the caller; attribution does not. The findings this
        sweep records stay SYSTEM because the runtime drifted on its own, but
        deciding *who may ask for a sweep* is still a question about the caller.
        """

        authorize(principal, Permission.ADMIN)

        with self._unit_of_work() as uow:
            operation = uow.operations.begin(
                idempotency_key=idempotency_key,
                type=OperationType.DEPLOYMENT_RECONCILE,
                target_id="system",
                request_fingerprint="reconcile",
                correlation_id=correlation_id,
            )
            if operation.state.is_terminal:
                return operation
            uow.commit()

        return self._execute_reconcile(operation.id, correlation_id)

    def _execute_reconcile(self, operation_id: UUID, correlation_id: UUID) -> Operation:
        with self._unit_of_work() as uow:
            if uow.operations.claim(operation_id) is None:
                return self._current(operation_id)
            # Read before Docker is, so a version deployed meanwhile is not expected.
            expected = uow.deployments.list_live_versions()
            uow.commit()

        try:
            observed = self._runtime.reconcile()
            absent = self._absent(expected, observed)
        except RuntimeUnavailable:
            return self._fail_operation(operation_id, UNAVAILABLE)
        except RuntimeExecutionError as error:
            return self._fail_operation(operation_id, error.failure)

        mismatches = 0
        with self._unit_of_work() as uow:
            for managed in observed:
                version = (
                    uow.deployments.find_version(managed.version_id)
                    if managed.version_id is not None
                    else None
                )
                reason = _mismatch_reason(version, managed.status.healthy)
                if reason is not None:
                    mismatches += 1
                    # Never auto-delete an unknown resource (docs 11); record it.
                    uow.audit.record(
                        AuditEvent(
                            actor_type=ActorType.SYSTEM,
                            action=f"deployment.reconcile.{reason}",
                            target_type="runtime",
                            target_id=managed.container_id,
                            correlation_id=correlation_id,
                            metadata={"version_id": str(managed.version_id)},
                        )
                    )
            for version in absent:
                # A stop during the sweep removes a container legitimately, and
                # it changes the version's state first.
                current = uow.deployments.find_version(version.id)
                if current is None or current.state not in _LIVE:
                    continue
                mismatches += 1
                uow.audit.record(
                    AuditEvent(
                        actor_type=ActorType.SYSTEM,
                        action="deployment.reconcile.missing_runtime",
                        target_type="runtime",
                        target_id=str(version.container_id),
                        correlation_id=correlation_id,
                        metadata={
                            "version_id": str(version.id),
                            "state": current.state.value,
                        },
                    )
                )
            completed = uow.operations.complete(
                operation_id,
                {"observed": str(len(observed)), "mismatches": str(mismatches)},
            )
            uow.commit()
            return completed

    def _absent(
        self,
        expected: tuple[DeploymentVersion, ...],
        observed: tuple[ManagedRuntime, ...],
    ) -> list[DeploymentVersion]:
        """Versions whose container Docker confirms is gone.

        Each one is asked about by id. A container that merely could not be
        inspected raises RuntimeUnavailable, which fails the sweep instead of
        reporting a loss nobody has seen.
        """

        seen = {managed.container_id for managed in observed}
        return [
            version
            for version in expected
            if version.container_id is not None
            and version.container_id not in seen
            and not self._runtime.inspect(version.container_id).present
        ]
