"""Version build/start/stop use cases (docs 03/04; Module 5).

This service turns an accepted package into a running version by driving the
runtime through the lifecycle: build the image, start the container, reach
READY -- or FAIL the attempt with a safe diagnosis. It never holds a database
transaction across runtime work (docs 04): every build/start/stop happens
between committed transactions, and intent is persisted before the side effect.

Execution is inline, exactly as package validation is (Module 3, decision D-1):
the durable operation is created and completed in-process. Because that
operation is durable, idempotent, and correlated, moving execution behind a
background worker later needs no change to the HTTP contract -- the operation
would simply carry its inputs and be claimed by `claim_next` instead of run
here. That worker daemon remains deferred (ADR-006/ADR-010).

Activation and reconciliation are separate services; this one owns the path a
version takes from an accepted package to a stopped container.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from forgeml.features.audit.domain.models import AuditEvent
from forgeml.features.deployments.domain.models import (
    Deployment,
    DeploymentVersion,
    DesiredState,
    ResourcePolicy,
    VersionState,
)
from forgeml.features.deployments.domain.rules import (
    can_transition,
    mark_active,
    mark_built,
    mark_failed,
    mark_ready,
    mark_stop_abandoned,
    mark_stopped,
    mark_stopping,
)
from forgeml.features.deployments.interfaces.runtime_manager import (
    RuntimeExecutionError,
    RuntimeManager,
    RuntimeUnavailable,
)
from forgeml.features.deployments.use_cases.support import (
    UNAVAILABLE,
    OperationAwareService,
    UnitOfWorkFactory,
    invalid_transition,
    latest_contract,
    missing,
    not_accepted,
)
from forgeml.features.identity.domain.models import Permission, Principal
from forgeml.features.identity.use_cases.authorization import authorize
from forgeml.features.operations.domain.models import (
    Operation,
    OperationFailure,
    OperationState,
    OperationType,
)
from forgeml.features.packages.domain.generator import generate
from forgeml.features.packages.domain.models import InferenceContract

_LOGGER = logging.getLogger("forgeml.deployments")


def _deploy_fingerprint(package_id: UUID, policy: ResourcePolicy) -> str:
    parts = (
        str(package_id),
        str(policy.cpu_millicores),
        str(policy.memory_mib),
        str(policy.pids_limit),
    )
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


def _failure_of(error: Exception) -> OperationFailure:
    """What to record when a build or start raises.

    Nothing may escape: the version and its operation are already saved as in
    progress, and only the request that is running can finish them.
    """

    if isinstance(error, RuntimeUnavailable):
        return UNAVAILABLE
    if isinstance(error, RuntimeExecutionError):
        return error.failure
    _LOGGER.error(
        "A deploy failed unexpectedly: %s",
        error,
        exc_info=error,
        extra={"event": "deployment_failed"},
    )
    return OperationFailure(
        code="deployment_failed",
        message="the deploy failed unexpectedly; the server log has the cause",
    )


class DeploymentLifecycleService(OperationAwareService):
    """Creates deployments and drives a version from build to stop."""

    def __init__(
        self, unit_of_work: UnitOfWorkFactory, runtime: RuntimeManager
    ) -> None:
        super().__init__(unit_of_work)
        self._runtime = runtime

    # -- commands ----------------------------------------------------------

    def create_deployment(
        self, name: str, correlation_id: UUID, principal: Principal
    ) -> Deployment:
        authorize(principal, Permission.WRITE)
        with self._unit_of_work() as uow:
            deployment = uow.deployments.create_deployment(name, DesiredState.RUNNING)
            uow.audit.record(
                AuditEvent(
                    actor_type=principal.actor_type,
                    actor_id=principal.actor_id,
                    action="deployment.created",
                    target_type="deployment",
                    target_id=str(deployment.id),
                    correlation_id=correlation_id,
                    metadata={"name": name},
                )
            )
            uow.commit()
        return deployment

    def deploy_version(
        self,
        deployment_id: UUID,
        package_id: UUID,
        resource_policy: ResourcePolicy,
        idempotency_key: str,
        correlation_id: UUID,
        principal: Principal,
    ) -> Operation:
        """Build and start a new version of an accepted package."""

        authorize(principal, Permission.WRITE)
        with self._unit_of_work() as uow:
            if uow.deployments.find_deployment(deployment_id) is None:
                raise missing("deployment")
            package = uow.packages.find_by_id(package_id)
            if package is None:
                raise missing("package")
            contract = latest_contract(uow, package_id)
            if contract is None:
                raise not_accepted()
            operation = uow.operations.begin(
                idempotency_key=idempotency_key,
                type=OperationType.DEPLOYMENT_VERSION_DEPLOY,
                target_id=str(deployment_id),
                request_fingerprint=_deploy_fingerprint(package_id, resource_policy),
                correlation_id=correlation_id,
            )
            if operation.state.is_terminal:
                return operation
            checksum = package.sha256
            uow.commit()

        return self._execute_deploy(
            operation.id,
            deployment_id,
            package_id,
            resource_policy,
            contract,
            checksum,
            correlation_id,
            principal,
        )

    def stop_version(
        self,
        version_id: UUID,
        idempotency_key: str,
        correlation_id: UUID,
        principal: Principal,
        deployment_id: UUID | None = None,
    ) -> Operation:
        """Stop a READY version and remove its container.

        With `deployment_id`, only if the version belongs to that deployment.
        """

        authorize(principal, Permission.WRITE)
        with self._unit_of_work() as uow:
            version = uow.deployments.find_version(version_id)
            if version is None or deployment_id not in (None, version.deployment_id):
                raise missing("deployment_version")
            operation = uow.operations.begin(
                idempotency_key=idempotency_key,
                type=OperationType.DEPLOYMENT_VERSION_STOP,
                target_id=str(version_id),
                request_fingerprint=str(version_id),
                correlation_id=correlation_id,
            )
            # A repeated request gets its original answer, whatever has happened
            # to the version since. Only new work is checked against its state.
            if operation.state is not OperationState.PENDING:
                return operation
            if not can_transition(version.state, VersionState.STOPPING):
                raise invalid_transition(version.state, "stopped")
            uow.commit()

        return self._execute_stop(
            operation.id, version.deployment_id, version_id, correlation_id, principal
        )

    # -- execution ---------------------------------------------------------

    def _execute_deploy(
        self,
        operation_id: UUID,
        deployment_id: UUID,
        package_id: UUID,
        policy: ResourcePolicy,
        contract: InferenceContract,
        checksum: str,
        correlation_id: UUID,
        principal: Principal | None = None,
    ) -> Operation:
        version = self._claim_and_create_version(
            operation_id, deployment_id, package_id, policy, correlation_id, principal
        )
        if version is None:
            return self._current(operation_id)

        # Build and start run outside any transaction (docs 04). Intent (the
        # image reference) is persisted the moment it is known.
        try:
            context = generate(contract, checksum=checksum)
            image = self._runtime.build(version.id, context, checksum, policy)
        except Exception as error:
            return self._fail_attempt(
                operation_id, version, _failure_of(error), correlation_id, principal
            )

        version = mark_built(version, image_ref=image.image_ref)
        self._save_version(version)

        try:
            container = self._runtime.start(version.id, image, policy)
        except Exception as error:
            return self._fail_attempt(
                operation_id, version, _failure_of(error), correlation_id, principal
            )

        version = mark_ready(
            version, container_id=container.container_id, endpoint=container.endpoint
        )
        with self._unit_of_work() as uow:
            uow.deployments.save_version(version)
            uow.audit.record(self._event("ready", version, correlation_id, principal))
            completed = uow.operations.complete(
                operation_id,
                {"version_id": str(version.id), "state": version.state.value},
            )
            uow.commit()
            return completed

    def _claim_and_create_version(
        self,
        operation_id: UUID,
        deployment_id: UUID,
        package_id: UUID,
        policy: ResourcePolicy,
        correlation_id: UUID,
        principal: Principal | None = None,
    ) -> DeploymentVersion | None:
        with self._unit_of_work() as uow:
            if uow.operations.claim(operation_id) is None:
                # A duplicate in-flight request already holds it: create no
                # second version and let the caller report the current state.
                return None
            # Held until commit: two deploys must not read the same attempt number.
            uow.deployments.lock_deployment(deployment_id)
            attempt = uow.deployments.next_attempt(deployment_id, package_id)
            version = DeploymentVersion(
                id=uuid4(),
                deployment_id=deployment_id,
                package_id=package_id,
                attempt=attempt,
                state=VersionState.BUILDING,
                resource_policy=policy,
                created_at=datetime.now(tz=UTC),
                updated_at=datetime.now(tz=UTC),
            )
            uow.deployments.add_version(version)
            uow.audit.record(
                self._event("building", version, correlation_id, principal)
            )
            uow.commit()
            return version

    def _execute_stop(
        self,
        operation_id: UUID,
        deployment_id: UUID,
        version_id: UUID,
        correlation_id: UUID,
        principal: Principal | None = None,
    ) -> Operation:
        with self._unit_of_work() as uow:
            if uow.operations.claim(operation_id) is None:
                return self._current(operation_id)
            # The lock comes before the read. Activation takes the same one, so
            # it either finishes first or finds this version already STOPPING.
            deployment = uow.deployments.lock_deployment(deployment_id)
            version = uow.deployments.find_version(version_id)
            if deployment is None or version is None:  # pragma: no cover
                raise missing("deployment_version")
            if not can_transition(version.state, VersionState.STOPPING):
                failed = uow.operations.fail(
                    operation_id,
                    OperationFailure(
                        code="invalid_state_transition",
                        message=f"a {version.state.value} version cannot be stopped",
                    ),
                )
                uow.commit()
                return failed
            # Docs 04: the route is removed *before* the container stops, so a
            # prediction never resolves to a version about to disappear.
            was_active = deployment.active_version_id == version_id
            if was_active:
                uow.deployments.save_deployment(
                    replace(deployment, active_version_id=None)
                )
            version = mark_stopping(version)
            uow.deployments.save_version(version)
            uow.commit()

        failure = self._remove_container(version)
        if failure is not None:
            return self._undo_stop(
                operation_id, version, was_active, failure, correlation_id, principal
            )

        stopped = mark_stopped(version)
        with self._unit_of_work() as uow:
            uow.deployments.save_version(stopped)
            uow.audit.record(self._event("stopped", stopped, correlation_id, principal))
            completed = uow.operations.complete(
                operation_id,
                {"version_id": str(stopped.id), "state": stopped.state.value},
            )
            uow.commit()
            return completed

    def _remove_container(self, version: DeploymentVersion) -> OperationFailure | None:
        """Remove the container. Returns why it is still there, or None if gone."""

        if version.container_id is None:
            return None
        try:
            self._runtime.stop(version.container_id)
            return None
        except RuntimeUnavailable:
            failure = UNAVAILABLE
        except RuntimeExecutionError as error:
            failure = error.failure
        # A removal that timed out may still have worked, so look before failing.
        try:
            present = self._runtime.inspect(version.container_id).present
        except RuntimeUnavailable:
            return failure
        return failure if present else None

    def _undo_stop(
        self,
        operation_id: UUID,
        version: DeploymentVersion,
        was_active: bool,
        failure: OperationFailure,
        correlation_id: UUID,
        principal: Principal | None,
    ) -> Operation:
        """Put a version back after its container could not be removed.

        The route returns only to a runtime seen healthy, and only if no other
        version has taken it meanwhile. Otherwise the version is left READY,
        where it can be stopped again or activated.
        """

        healthy = was_active and self._is_healthy(version)
        restored = mark_stop_abandoned(version)
        with self._unit_of_work() as uow:
            deployment = uow.deployments.lock_deployment(version.deployment_id)
            if healthy and deployment and deployment.active_version_id is None:
                restored = mark_active(restored)
                uow.deployments.save_deployment(
                    replace(deployment, active_version_id=version.id)
                )
            uow.deployments.save_version(restored)
            uow.audit.record(
                self._event("stop_failed", restored, correlation_id, principal)
            )
            failed = uow.operations.fail(operation_id, failure)
            uow.commit()
            return failed

    def _is_healthy(self, version: DeploymentVersion) -> bool:
        if version.container_id is None:  # pragma: no cover - nothing to remove
            return False
        try:
            status = self._runtime.inspect(version.container_id)
        except RuntimeUnavailable:
            return False
        return status.present and status.running and status.healthy

    def _fail_attempt(
        self,
        operation_id: UUID,
        version: DeploymentVersion,
        failure: OperationFailure,
        correlation_id: UUID,
        principal: Principal | None = None,
    ) -> Operation:
        failed_version = mark_failed(version, failure)
        with self._unit_of_work() as uow:
            uow.deployments.save_version(failed_version)
            uow.audit.record(
                self._event("failed", failed_version, correlation_id, principal)
            )
            failed = uow.operations.fail(operation_id, failure)
            uow.commit()
            return failed
