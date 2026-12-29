"""FastAPI application composition root."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from forgeml.core.config import AppSettings
from forgeml.core.errors import AppError
from forgeml.features.deployments.adapters.docker_runtime import DockerRuntimeManager
from forgeml.features.deployments.api.routes import (
    create_admin_router,
    create_deployment_router,
)
from forgeml.features.deployments.use_cases.services import DeploymentServices
from forgeml.features.identity.api.authentication import AuthenticationMiddleware
from forgeml.features.identity.interfaces.credential_verifier import CredentialVerifier
from forgeml.features.identity.use_cases.api_keys import ApiKeyVerifier
from forgeml.features.operations.api.routes import create_operation_router
from forgeml.features.operations.use_cases.read_operation import OperationService
from forgeml.features.packages.adapters.filesystem_artifact_store import (
    FilesystemArtifactStore,
)
from forgeml.features.packages.adapters.zip_archive import ZipArchiveReader
from forgeml.features.packages.api.routes import create_package_router
from forgeml.features.packages.use_cases.upload_package import PackageService
from forgeml.features.predictions.adapters.http_gateway import HttpPredictionGateway
from forgeml.features.predictions.api.routes import create_prediction_router
from forgeml.features.predictions.use_cases.route_manager import RouteManager
from forgeml.shared.api.body_limit import BodyLimitMiddleware
from forgeml.shared.api.error_handlers import register_error_handlers
from forgeml.shared.api.health import create_health_router
from forgeml.shared.api.request_context import RequestContextMiddleware
from forgeml.shared.database.provider import DatabaseProvider

API_PREFIX = "/v1"


class Container:
    """The dependency graph, wired once and shared by the routes."""

    def __init__(self, settings: AppSettings) -> None:
        self.database = DatabaseProvider(settings)
        store = FilesystemArtifactStore(settings.artifact_root)
        reader = ZipArchiveReader()
        self.packages = PackageService(
            unit_of_work=self.database.unit_of_work,
            store=store,
            reader=reader,
            limits=settings.package_limits,
        )
        self.operations = OperationService(unit_of_work=self.database.unit_of_work)
        # Epic 1: the credential verifier. ApiKeyVerifier is one implementation
        # of the CredentialVerifier port; a future JWT or OIDC verifier is
        # composed here and nothing above this line changes (ADR-024).
        self.verifier = ApiKeyVerifier(unit_of_work=self.database.unit_of_work)
        # Module 6: the real runtime. The Docker adapter resolves the package
        # archive through the same artifact store and reads its src/ into the
        # build context; nothing above the RuntimeManager port changes.
        runtime = DockerRuntimeManager(
            store=store, reader=reader, limits=settings.package_limits
        )
        # ForgeML 0.9: the deployment use cases are four services -- queries,
        # lifecycle, activation, reconciliation -- bundled here and wired once.
        self.deployments = DeploymentServices.create(
            unit_of_work=self.database.unit_of_work, runtime=runtime
        )
        # Module 7: the platform routing layer. RouteManager resolves the active
        # version through the deployment read model, health-checks through the
        # same runtime port, and forwards predictions through the HTTP gateway.
        # It never touches Docker directly.
        self.routing = RouteManager(
            deployments=self.deployments.queries,
            runtime=runtime,
            gateway=HttpPredictionGateway(),
            health_cache_seconds=2.0,
        )


_LOGGER = logging.getLogger("forgeml.startup")


def create_application(
    settings: AppSettings, verifier: CredentialVerifier | None = None
) -> FastAPI:
    """Create the control-plane application with its dependencies wired.

    `verifier` is a composition seam, not a switch. It exists because ADR-024
    anticipates a JWT or OIDC verifier being composed here, and because tests
    that run without a metadata database still have to authenticate -- ADR-025
    left no bypass for them to disable. Passing None composes the real
    ApiKeyVerifier, which is what `bootstrap` does and the only thing a
    deployment can do: there is no setting, environment variable, or header
    that reaches this argument.
    """

    container = Container(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Docs 11: startup fails closed when the database is unavailable. The
        # recovery sweep both performs ADR-016's crash recovery and proves the
        # database answers. The readiness check comes first, so a database that
        # still needs a migration is reported as that and is left untouched.
        try:
            container.database.check_readiness()
        except AppError as error:
            # Uvicorn's own report of this is suppressed as third-party output.
            _LOGGER.error(error.message, extra={"event": "startup_refused"})
            raise
        container.database.recover_orphaned_operations()
        yield
        container.database.dispose()

    app = FastAPI(
        title="ForgeML Control Plane",
        version=settings.service_version,
        docs_url=None,
        redoc_url=None,
        # The schema is published; the interactive explorers are not. Docs 11
        # keeps the control plane on an administrative network until an
        # authorization ADR exists, and a browsable console invites exactly the
        # exposure that decision has not yet been made.
        openapi_url=f"{API_PREFIX}/openapi.json",
        lifespan=lifespan,
    )
    app.state.container = container

    register_error_handlers(app)
    app.include_router(
        create_health_router(settings, container.database.check_readiness)
    )
    app.include_router(create_package_router(container.packages), prefix=API_PREFIX)
    app.include_router(create_operation_router(container.operations), prefix=API_PREFIX)
    app.include_router(
        create_deployment_router(container.deployments), prefix=API_PREFIX
    )
    app.include_router(
        create_admin_router(container.deployments.reconciliation), prefix=API_PREFIX
    )
    app.include_router(create_prediction_router(container.routing), prefix=API_PREFIX)
    # Order matters. add_middleware prepends, so the last added is outermost:
    # request context wraps authentication, which means a 401 still carries a
    # server-owned request id and is still logged like any other response.
    # The body limit sits inside authentication, so an unauthenticated request is
    # refused without its body being looked at.
    app.add_middleware(
        BodyLimitMiddleware,
        upload_path=f"{API_PREFIX}/packages",
        max_archive_bytes=settings.package_limits.max_archive_bytes,
    )
    app.add_middleware(
        AuthenticationMiddleware, verifier=verifier or container.verifier
    )
    app.add_middleware(RequestContextMiddleware)
    return app
