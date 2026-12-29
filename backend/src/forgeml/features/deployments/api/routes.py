"""Deployment routes (docs 12).

The lifecycle-bearing endpoints -- create a version, activate it, stop it,
reconcile -- are long-running commands, so they return 202 with a durable
operation the client polls, exactly like package upload. Reads return the
resource directly.

The router adapts transport to use cases and holds no lifecycle policy of its
own. It takes the deployment services as a bundle and names the responsibility
it is calling, so the reader can see which use case each route belongs to.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Response, status

from forgeml.core.correlation import current_request_id, new_request_id
from forgeml.core.errors import AppError, ErrorCategory
from forgeml.features.deployments.api.schemas import (
    CreateDeploymentRequest,
    CreateVersionRequest,
    DeploymentListResponse,
    DeploymentResource,
    ResourcePolicyModel,
    VersionResource,
)
from forgeml.features.deployments.use_cases.reconciliation import ReconciliationService
from forgeml.features.deployments.use_cases.services import DeploymentServices
from forgeml.features.identity.api.authentication import CurrentPrincipal
from forgeml.features.operations.api.schemas import OperationResource
from forgeml.shared.api.schemas import ErrorEnvelope
from forgeml.shared.api.wire import (
    DEFAULT_PAGE_SIZE,
    Cursor,
    IdempotencyKey,
    PageLimit,
    decode_cursor,
    encode_cursor,
)

_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorEnvelope},
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
    500: {"model": ErrorEnvelope},
    503: {"model": ErrorEnvelope},
}


def _correlation_id() -> UUID:
    return UUID(current_request_id() or new_request_id())


def _require_key(idempotency_key: str | None) -> str:
    if idempotency_key is None:
        raise AppError(
            category=ErrorCategory.BAD_REQUEST,
            code="idempotency_key_required",
            message="An Idempotency-Key header is required.",
        )
    return idempotency_key


def create_deployment_router(services: DeploymentServices) -> APIRouter:
    """Create the deployment routes bound to the deployment use cases."""

    router = APIRouter(prefix="/deployments", tags=["deployments"])

    @router.post(
        "",
        response_model=DeploymentResource,
        status_code=status.HTTP_201_CREATED,
        responses=_ERRORS,
        summary="Create a named deployment",
    )
    def create_deployment(
        body: CreateDeploymentRequest, principal: CurrentPrincipal
    ) -> DeploymentResource:
        deployment = services.lifecycle.create_deployment(
            body.name, _correlation_id(), principal
        )
        return DeploymentResource.of(deployment)

    @router.get(
        "",
        response_model=DeploymentListResponse,
        responses=_ERRORS,
        summary="List deployments, newest first",
    )
    def list_deployments(
        principal: CurrentPrincipal,
        limit: Annotated[PageLimit, Query()] = DEFAULT_PAGE_SIZE,
        cursor: Annotated[Cursor | None, Query()] = None,
    ) -> DeploymentListResponse:
        page = services.queries.list_deployments(
            limit=limit, cursor=decode_cursor(cursor), principal=principal
        )
        return DeploymentListResponse(
            items=tuple(DeploymentResource.of(item) for item in page.items),
            next_cursor=encode_cursor(page.next_cursor),
        )

    @router.get(
        "/{deployment_id}",
        response_model=DeploymentResource,
        responses=_ERRORS,
        summary="Read one deployment",
    )
    def read_deployment(
        deployment_id: UUID, principal: CurrentPrincipal
    ) -> DeploymentResource:
        return DeploymentResource.of(
            services.queries.get_deployment(deployment_id, principal)
        )

    @router.post(
        "/{deployment_id}/versions",
        response_model=OperationResource,
        status_code=status.HTTP_202_ACCEPTED,
        responses=_ERRORS,
        summary="Build and start a new version of an accepted package",
    )
    def create_version(
        deployment_id: UUID,
        body: CreateVersionRequest,
        response: Response,
        principal: CurrentPrincipal,
        idempotency_key: Annotated[IdempotencyKey | None, Header()] = None,
    ) -> OperationResource:
        policy = (body.resource_policy or ResourcePolicyModel()).to_domain()
        operation = services.lifecycle.deploy_version(
            deployment_id=deployment_id,
            package_id=body.package_id,
            resource_policy=policy,
            idempotency_key=_require_key(idempotency_key),
            correlation_id=_correlation_id(),
            principal=principal,
        )
        response.headers["Location"] = f"/v1/operations/{operation.id}"
        return OperationResource.of(operation)

    @router.get(
        "/{deployment_id}/versions/{version_id}",
        response_model=VersionResource,
        responses=_ERRORS,
        summary="Read one deployment version",
    )
    def read_version(
        deployment_id: UUID, version_id: UUID, principal: CurrentPrincipal
    ) -> VersionResource:
        return VersionResource.of(
            services.queries.get_version(version_id, principal, deployment_id)
        )

    @router.post(
        "/{deployment_id}/versions/{version_id}/activate",
        response_model=OperationResource,
        status_code=status.HTTP_202_ACCEPTED,
        responses=_ERRORS,
        summary="Activate a ready version as the deployment's route target",
    )
    def activate_version(
        deployment_id: UUID,
        version_id: UUID,
        response: Response,
        principal: CurrentPrincipal,
        idempotency_key: Annotated[IdempotencyKey | None, Header()] = None,
    ) -> OperationResource:
        operation = services.activation.activate_version(
            deployment_id=deployment_id,
            version_id=version_id,
            idempotency_key=_require_key(idempotency_key),
            correlation_id=_correlation_id(),
            principal=principal,
        )
        response.headers["Location"] = f"/v1/operations/{operation.id}"
        return OperationResource.of(operation)

    @router.post(
        "/{deployment_id}/versions/{version_id}/stop",
        response_model=OperationResource,
        status_code=status.HTTP_202_ACCEPTED,
        responses=_ERRORS,
        summary="Stop a running version",
    )
    def stop_version(
        deployment_id: UUID,
        version_id: UUID,
        response: Response,
        principal: CurrentPrincipal,
        idempotency_key: Annotated[IdempotencyKey | None, Header()] = None,
    ) -> OperationResource:
        operation = services.lifecycle.stop_version(
            deployment_id=deployment_id,
            version_id=version_id,
            idempotency_key=_require_key(idempotency_key),
            correlation_id=_correlation_id(),
            principal=principal,
        )
        response.headers["Location"] = f"/v1/operations/{operation.id}"
        return OperationResource.of(operation)

    return router


def create_admin_router(service: ReconciliationService) -> APIRouter:
    """Operator reconciliation route (docs 12)."""

    router = APIRouter(prefix="/admin", tags=["admin"])

    @router.post(
        "/reconcile",
        response_model=OperationResource,
        status_code=status.HTTP_202_ACCEPTED,
        responses=_ERRORS,
        summary="Reconcile runtime resources against records",
    )
    def reconcile(
        response: Response,
        principal: CurrentPrincipal,
        idempotency_key: Annotated[IdempotencyKey | None, Header()] = None,
    ) -> OperationResource:
        # The principal authorizes the sweep; it does not attribute its
        # findings. A reconciliation finding says the runtime drifted from the
        # record -- an observation the container made true on its own, not an
        # act by whoever asked to look -- so the audit rows stay SYSTEM while
        # ADMIN decides who may ask.
        operation = service.reconcile(
            idempotency_key=_require_key(idempotency_key),
            correlation_id=_correlation_id(),
            principal=principal,
        )
        response.headers["Location"] = f"/v1/operations/{operation.id}"
        return OperationResource.of(operation)

    return router
