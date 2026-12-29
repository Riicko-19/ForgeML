"""PostgreSQL implementation of `DeploymentRepository`."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import func, literal, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from forgeml.features.deployments.domain.models import (
    Deployment,
    DeploymentVersion,
    DesiredState,
    VersionState,
)
from forgeml.features.deployments.interfaces.deployment_repository import DeploymentPage
from forgeml.shared.database import mappers
from forgeml.shared.database.repository_helpers import (
    conflict,
    decode_cursor,
    encode_cursor,
    not_found,
)
from forgeml.shared.database.tables import (
    DeploymentRow,
    DeploymentVersionRow,
)


class SqlAlchemyDeploymentRepository:
    """Deployment and version records backed by PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_deployment(self, name: str, desired_state: DesiredState) -> Deployment:
        row = DeploymentRow(id=uuid4(), name=name, desired_state=desired_state.value)
        try:
            with self._session.begin_nested():
                self._session.add(row)
        except IntegrityError as error:
            # The unique name index arbitrated: the name is already taken.
            raise conflict(
                "deployment_name_taken",
                "a deployment with this name already exists",
            ) from error
        return mappers.to_deployment(row)

    def find_deployment(self, deployment_id: UUID) -> Deployment | None:
        row = self._session.get(DeploymentRow, deployment_id)
        return mappers.to_deployment(row) if row else None

    def find_deployment_by_name(self, name: str) -> Deployment | None:
        row = self._session.execute(
            select(DeploymentRow).where(DeploymentRow.name == name)
        ).scalar_one_or_none()
        return mappers.to_deployment(row) if row else None

    def list_deployments(self, limit: int, cursor: str | None = None) -> DeploymentPage:
        query = select(DeploymentRow).order_by(
            DeploymentRow.created_at.desc(), DeploymentRow.id.desc()
        )
        if cursor is not None:
            created_at, identifier = decode_cursor(cursor)
            query = query.where(
                tuple_(DeploymentRow.created_at, DeploymentRow.id)
                < tuple_(literal(created_at), literal(identifier))
            )
        rows = list(self._session.execute(query.limit(limit + 1)).scalars())
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = (
            encode_cursor(page[-1].created_at, page[-1].id) if has_more else None
        )
        return DeploymentPage(
            items=tuple(mappers.to_deployment(row) for row in page),
            next_cursor=next_cursor,
        )

    def lock_deployment(self, deployment_id: UUID) -> Deployment | None:
        row = self._session.execute(
            select(DeploymentRow)
            .where(DeploymentRow.id == deployment_id)
            .with_for_update()
        ).scalar_one_or_none()
        return mappers.to_deployment(row) if row else None

    def save_deployment(self, deployment: Deployment) -> None:
        row = self._session.get(DeploymentRow, deployment.id)
        if row is None:
            raise not_found("deployment")
        row.desired_state = deployment.desired_state.value
        row.active_version_id = deployment.active_version_id
        self._session.flush()

    def add_version(self, version: DeploymentVersion) -> None:
        self._session.add(
            DeploymentVersionRow(
                id=version.id,
                deployment_id=version.deployment_id,
                package_id=version.package_id,
                attempt=version.attempt,
                state=version.state.value,
                resource_policy=mappers.resource_policy_to_json(
                    version.resource_policy
                ),
                image_ref=version.image_ref,
                container_id=version.container_id,
                endpoint=version.endpoint,
                failure=mappers.failure_to_json(version.failure),
            )
        )
        self._session.flush()

    def find_version(self, version_id: UUID) -> DeploymentVersion | None:
        row = self._session.get(DeploymentVersionRow, version_id)
        return mappers.to_version(row) if row else None

    def list_versions(self, deployment_id: UUID) -> tuple[DeploymentVersion, ...]:
        rows = self._session.execute(
            select(DeploymentVersionRow)
            .where(DeploymentVersionRow.deployment_id == deployment_id)
            .order_by(DeploymentVersionRow.attempt.desc())
        ).scalars()
        return tuple(mappers.to_version(row) for row in rows)

    def list_live_versions(self) -> tuple[DeploymentVersion, ...]:
        live = (VersionState.READY.value, VersionState.ACTIVE.value)
        rows = self._session.execute(
            select(DeploymentVersionRow)
            .where(DeploymentVersionRow.state.in_(live))
            .order_by(DeploymentVersionRow.created_at, DeploymentVersionRow.id)
        ).scalars()
        return tuple(mappers.to_version(row) for row in rows)

    def save_version(self, version: DeploymentVersion) -> None:
        row = self._session.get(DeploymentVersionRow, version.id)
        if row is None:
            raise not_found("deployment_version")
        row.state = version.state.value
        row.image_ref = version.image_ref
        row.container_id = version.container_id
        row.endpoint = version.endpoint
        row.failure = mappers.failure_to_json(version.failure)
        self._session.flush()

    def next_attempt(self, deployment_id: UUID, package_id: UUID) -> int:
        highest = self._session.execute(
            select(func.max(DeploymentVersionRow.attempt)).where(
                DeploymentVersionRow.deployment_id == deployment_id,
                DeploymentVersionRow.package_id == package_id,
            )
        ).scalar_one()
        return (highest or 0) + 1
