"""What each role may and may not do (ADR-027).

The matrix is derived, not written out: every use case declares the permission
it requires, and each role is asserted to be admitted exactly when it holds that
permission. So the table in ADR-027 and the behaviour of the system cannot drift
apart -- changing one without the other fails here.

These drive the services directly, because that is where ADR-019 put the
authorization boundary. The HTTP tests below only confirm the refusal reaches
the client as a 403 with the frozen envelope.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

import pytest

from forgeml.core.config import AppSettings, PackageLimits
from forgeml.core.errors import AppError, ErrorCategory
from forgeml.features.deployments.domain.models import ResourcePolicy
from forgeml.features.deployments.use_cases.services import DeploymentServices
from forgeml.features.identity.domain.models import (
    ROLE_PERMISSIONS,
    Permission,
    Principal,
    Role,
)
from forgeml.features.operations.use_cases.read_operation import OperationService
from forgeml.features.packages.use_cases.upload_package import PackageService
from forgeml.features.predictions.use_cases.route_manager import RouteManager
from tests.fake_runtime import FakeRuntimeManager
from tests.fakes import InMemoryUnitOfWork
from tests.support import ASGITestClient, principal_with, stub_application

CORR = uuid4()
POLICY = ResourcePolicy()

#: Every use case, with the permission it requires. One row per entry point.
Case = tuple[Permission, Callable[[Principal], object]]


def _cases() -> dict[str, Case]:
    uow = InMemoryUnitOfWork()
    runtime = FakeRuntimeManager()
    deployments = DeploymentServices.create(lambda: uow, runtime)
    packages = PackageService(
        unit_of_work=lambda: uow,
        store=None,  # type: ignore[arg-type]
        reader=None,  # type: ignore[arg-type]
        limits=PackageLimits(),
    )
    operations = OperationService(lambda: uow)
    routing = RouteManager(deployments.queries, runtime, None)  # type: ignore[arg-type]

    return {
        "packages.list": (Permission.READ, lambda p: packages.list(10, None, p)),
        "packages.get": (Permission.READ, lambda p: packages.get(uuid4(), p)),
        "deployments.list": (
            Permission.READ,
            lambda p: deployments.queries.list_deployments(10, None, p),
        ),
        "deployments.get": (
            Permission.READ,
            lambda p: deployments.queries.get_deployment(uuid4(), p),
        ),
        "versions.get": (
            Permission.READ,
            lambda p: deployments.queries.get_version(uuid4(), p),
        ),
        "operations.get": (Permission.READ, lambda p: operations.get(uuid4(), p)),
        "deployments.create": (
            Permission.WRITE,
            lambda p: deployments.lifecycle.create_deployment("scorer", CORR, p),
        ),
        "versions.deploy": (
            Permission.WRITE,
            lambda p: deployments.lifecycle.deploy_version(
                uuid4(), uuid4(), POLICY, "k", CORR, p
            ),
        ),
        "versions.stop": (
            Permission.WRITE,
            lambda p: deployments.lifecycle.stop_version(uuid4(), "k", CORR, p),
        ),
        "versions.activate": (
            Permission.WRITE,
            lambda p: deployments.activation.activate_version(
                uuid4(), uuid4(), "k", CORR, p
            ),
        ),
        "admin.reconcile": (
            Permission.ADMIN,
            lambda p: deployments.reconciliation.reconcile("k", CORR, p),
        ),
        "predict": (
            Permission.PREDICT,
            lambda p: routing.predict("scorer", {"value": 1}, CORR, p),
        ),
    }


def _forbidden(error: BaseException | None) -> bool:
    return isinstance(error, AppError) and error.category is ErrorCategory.FORBIDDEN


@pytest.mark.parametrize("role", list(Role), ids=lambda role: role.value)
@pytest.mark.parametrize("case", sorted(_cases()), ids=str)
def test_a_role_is_admitted_exactly_where_it_holds_the_permission(
    role: Role, case: str
) -> None:
    """The whole authorization model, in one assertion.

    A permitted call may still fail for an ordinary reason -- these fixtures
    hold no records, so most reads raise NOT_FOUND. What must never happen is a
    403 for a role that holds the permission, or anything *but* a 403 for a role
    that does not.
    """

    permission, call = _cases()[case]
    principal = principal_with(role)
    allowed = permission in ROLE_PERMISSIONS[role]

    error: BaseException | None = None
    try:
        call(principal)
    except BaseException as raised:
        error = raised

    if allowed:
        assert not _forbidden(error), f"{role.value} should be allowed {case}"
    else:
        assert _forbidden(error), f"{role.value} should be refused {case}"


def test_a_predictor_key_cannot_reach_the_control_plane() -> None:
    """The most valuable boundary in the model, asserted on its own.

    A prediction credential is embedded in application code and distributed
    widely, so it is the one most likely to leak. It must grant the ability to
    call a model and nothing else -- above all, not the ability to deploy a
    different one.
    """

    predictor = principal_with(Role.PREDICTOR)
    cases = _cases()

    for name, (permission, call) in cases.items():
        if permission is Permission.PREDICT:
            continue
        with pytest.raises(AppError) as raised:
            call(predictor)
        assert raised.value.category is ErrorCategory.FORBIDDEN, name


def test_a_reader_key_cannot_change_anything() -> None:
    reader = principal_with(Role.READER)

    for name, (permission, call) in _cases().items():
        if permission is Permission.READ:
            continue
        with pytest.raises(AppError) as raised:
            call(reader)
        assert raised.value.category is ErrorCategory.FORBIDDEN, name


def test_only_an_admin_may_reconcile() -> None:
    """Reconciliation drives the Docker daemon, so it is separated from write."""

    permission, reconcile = _cases()["admin.reconcile"]

    assert permission is Permission.ADMIN
    for role in (Role.DEPLOYER, Role.READER, Role.PREDICTOR):
        with pytest.raises(AppError) as raised:
            reconcile(principal_with(role))
        assert raised.value.category is ErrorCategory.FORBIDDEN


def test_the_refusal_names_the_missing_permission_and_nothing_else() -> None:
    """Honest to the caller, and silent about everything else (ADR-027).

    The message says which permission was missing, because a caller who already
    authenticated can enumerate their own role from any successful call anyway,
    and an operator debugging a broken pipeline needs to know. It says nothing
    about the resource, which the check never looked at.
    """

    _, activate = _cases()["versions.activate"]

    with pytest.raises(AppError) as raised:
        activate(principal_with(Role.READER))

    assert raised.value.code == "permission_denied"
    assert "write" in raised.value.message
    assert raised.value.details == ()


# --------------------------------------------------------------------------
# The refusal over HTTP. The matrix above owns *what* is refused; these own
# *how* the refusal reaches the client.
# --------------------------------------------------------------------------


def test_a_refused_call_is_403_in_the_frozen_envelope(settings: AppSettings) -> None:
    app, token = stub_application(settings, role=Role.READER)

    response = ASGITestClient(app, credential=token).post(
        "/v1/deployments",
        content='{"name": "scorer"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"
    assert set(response.json()) == {"code", "message", "request_id"}
    assert response.json()["request_id"] == response.headers["x-request-id"]


def test_403_is_not_401_and_carries_no_challenge(settings: AppSettings) -> None:
    """Two different answers: *I do not know you* versus *the answer is no*.

    A `WWW-Authenticate` header on a 403 would invite a client to retry with a
    different credential, which is exactly the wrong advice: the credential was
    understood and found insufficient.
    """

    app, token = stub_application(settings, role=Role.PREDICTOR)
    client = ASGITestClient(app)

    refused = client.get(
        "/v1/deployments", headers={"Authorization": f"Bearer {token}"}
    )
    unauthenticated = client.get("/v1/deployments")

    assert refused.status_code == 403
    assert "www-authenticate" not in refused.headers
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["WWW-Authenticate"] == "Bearer"


def test_an_admin_reaches_what_a_reader_cannot(settings: AppSettings) -> None:
    reader_app, token = stub_application(settings, role=Role.READER)
    admin_app, admin_token = stub_application(settings, role=Role.ADMIN)

    refused = ASGITestClient(reader_app, credential=token).post(
        "/v1/admin/reconcile", headers={"Idempotency-Key": "rec-1"}
    )
    admitted = ASGITestClient(admin_app, credential=admin_token).post(
        "/v1/admin/reconcile", headers={"Idempotency-Key": "rec-1"}
    )

    assert refused.status_code == 403
    # The admin gets past authorization; without a database it fails later, and
    # "not 403" is the whole assertion.
    assert admitted.status_code != 403
