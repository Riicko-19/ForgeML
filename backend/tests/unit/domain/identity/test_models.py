"""Identity values (ADR-023)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from forgeml.features.identity.domain.models import (
    ROLE_PERMISSIONS,
    ActorType,
    ApiKey,
    Permission,
    Principal,
    Role,
)

NOW = datetime(2026, 7, 18, 12, 0, tzinfo=UTC)


def _key(**overrides: object) -> ApiKey:
    fields: dict[str, object] = {
        "id": uuid4(),
        "key_id": "a" * 16,
        "name": "ci",
        "secret_sha256": "b" * 64,
        "created_at": NOW,
        "role": Role.ADMIN,
    }
    fields.update(overrides)
    return ApiKey(**fields)  # type: ignore[arg-type]


def test_a_principal_carries_no_credential() -> None:
    """A Principal is *who* and *what they may do* -- never *how they proved it*.

    ADR-027 added resolved permissions; ADR-023's rule that no credential
    material lives here is unchanged, and it is the one worth asserting
    structurally: a secret or token field would reach an audit row and a log
    line, which is exactly what the split exists to prevent.
    """

    principal = Principal(actor_type=ActorType.OPERATOR, actor_id="abc")

    assert set(Principal.__slots__) == {"actor_type", "actor_id", "permissions"}
    assert principal.actor_id == "abc"
    # Fail-closed: a principal built without grants may do nothing.
    assert principal.permissions == frozenset()
    assert not principal.may(Permission.READ)


@pytest.mark.parametrize("actor_id", ["", "x" * 65, "with\nnewline", "null\x00byte"])
def test_an_unsafe_actor_id_is_refused(actor_id: str) -> None:
    """Identity reaches logs and audit rows, so it is bounded like they are."""

    with pytest.raises(ValueError):
        Principal(actor_type=ActorType.OPERATOR, actor_id=actor_id)


def test_a_fresh_key_is_usable() -> None:
    assert _key().is_usable(NOW)


def test_a_revoked_key_is_not_usable() -> None:
    assert not _key(revoked_at=NOW).is_usable(NOW + timedelta(seconds=1))


def test_an_expired_key_is_not_usable() -> None:
    assert not _key(expires_at=NOW).is_usable(NOW + timedelta(seconds=1))


def test_a_key_expiring_later_is_still_usable() -> None:
    assert _key(expires_at=NOW + timedelta(days=1)).is_usable(NOW)


def test_expiry_is_exclusive_at_the_boundary() -> None:
    """`expires_at == now` is expired. A key is not usable *at* its expiry."""

    assert not _key(expires_at=NOW).is_usable(NOW)


def test_a_revoked_and_expired_key_is_not_usable() -> None:
    assert not _key(revoked_at=NOW, expires_at=NOW).is_usable(NOW)


def test_a_key_authenticates_as_an_operator_identified_by_its_public_handle() -> None:
    """actor_id is the key_id, which is not secret by construction (ADR-024)."""

    key = _key(key_id="c" * 16)

    principal = key.principal()

    assert principal.actor_type is ActorType.OPERATOR
    assert principal.actor_id == "c" * 16
    assert key.secret_sha256 not in principal.actor_id


@pytest.mark.parametrize("role", list(Role))
def test_a_key_resolves_its_role_to_permissions(role: Role) -> None:
    """The one place a role becomes permissions (ADR-027)."""

    assert _key(role=role).principal().permissions == ROLE_PERMISSIONS[role]


def test_the_roles_grant_what_they_advertise() -> None:
    """The permission table, asserted rather than described.

    `predictor` is the row that matters most: it is the credential embedded in
    application code and distributed widely, and it must grant nothing but the
    ability to call a model.
    """

    assert ROLE_PERMISSIONS[Role.ADMIN] == frozenset(Permission)
    assert ROLE_PERMISSIONS[Role.DEPLOYER] == {
        Permission.READ,
        Permission.WRITE,
        Permission.PREDICT,
    }
    assert ROLE_PERMISSIONS[Role.READER] == {Permission.READ}
    assert ROLE_PERMISSIONS[Role.PREDICTOR] == {Permission.PREDICT}

    # Only admin may administer, and only admin holds everything.
    assert {
        role
        for role, granted in ROLE_PERMISSIONS.items()
        if Permission.ADMIN in granted
    } == {Role.ADMIN}
