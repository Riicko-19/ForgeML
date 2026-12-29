"""Lazy database lifecycle: engine, unit of work factory, and readiness.

The composition root wires this and never touches SQLAlchemy itself, which is
what keeps the ORM confined to this package (and the architecture test honest).

The engine is built on first use, not at import. Constructing the application
must not require a database -- the packaged wheel is smoke tested without one --
but any request that needs the metadata layer must fail closed when it is
absent rather than pretend to work.
"""

from __future__ import annotations

from sqlalchemy import Engine, inspect, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from forgeml.core.config import AppSettings, ConfigurationFailure
from forgeml.core.errors import AppError, ErrorCategory
from forgeml.features.deployments.domain.models import VersionState
from forgeml.shared.database.engine import (
    create_database_engine,
    create_session_factory,
)
from forgeml.shared.database.tables import SCHEMA_REVISION, DeploymentVersionRow
from forgeml.shared.database.unit_of_work import SqlAlchemyUnitOfWork
from forgeml.shared.interfaces.unit_of_work import UnitOfWork


def _unavailable(error: Exception) -> AppError:
    return AppError(
        category=ErrorCategory.DEPENDENCY_UNAVAILABLE,
        code="dependency_unavailable",
        message="The metadata database is unavailable.",
    )


def _migration_required() -> AppError:
    return AppError(
        category=ErrorCategory.DEPENDENCY_UNAVAILABLE,
        code="database_migration_required",
        message="The database schema does not match this version of ForgeML. "
        "Run `make migrate`.",
    )


class DatabaseProvider:
    """Owns the engine and hands out units of work."""

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None

    def unit_of_work(self) -> UnitOfWork:
        return SqlAlchemyUnitOfWork(self._factory())

    def recover_orphaned_operations(self) -> int:
        """Return operations abandoned by a previous process to the queue.

        ADR-016. This is the only caller: recovery that never runs is a comment,
        and an operation stranded in RUNNING is one a client polls forever.
        """

        with self.unit_of_work() as uow:
            recovered = uow.operations.recover_orphaned()
            uow.commit()
        self._settle_interrupted_versions()
        return recovered

    def _settle_interrupted_versions(self) -> None:
        """Settle versions a previous process was still working on.

        Nothing resumes a half-finished build. Repeating the deploy request makes
        a new version, so the old attempt must stop claiming to be in progress.

        An unfinished stop goes back to `ready`, where it can be stopped again. It
        has no route, and activating it re-checks that its container is healthy.
        """

        in_progress = (VersionState.BUILDING.value, VersionState.STARTING.value)
        with self._factory().begin() as session:
            session.execute(
                update(DeploymentVersionRow)
                .where(DeploymentVersionRow.state.in_(in_progress))
                .values(
                    state=VersionState.FAILED.value,
                    failure={
                        "code": "deployment_interrupted",
                        "message": "ForgeML stopped before this deploy finished",
                    },
                )
            )
            session.execute(
                update(DeploymentVersionRow)
                .where(DeploymentVersionRow.state == VersionState.STOPPING.value)
                .values(state=VersionState.READY.value)
            )

    def check_readiness(self) -> None:
        """Prove the database answers with the schema this code was written for.

        A readiness probe that does not check its own database is a lie, and an
        operator who trusts it routes traffic at a control plane that cannot
        serve it.
        """

        try:
            with self._connect().connect() as connection:
                # Alembic keeps the schema's revision in this table.
                revision = (
                    connection.scalar(text("SELECT version_num FROM alembic_version"))
                    if inspect(connection).has_table("alembic_version")
                    else None
                )
        except (ConfigurationFailure, SQLAlchemyError, AppError) as error:
            raise _unavailable(error) from error
        # An older schema answers queries, then rejects what this code writes.
        if revision != SCHEMA_REVISION:
            raise _migration_required()

    def dispose(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
            self._session_factory = None

    def _factory(self) -> sessionmaker[Session]:
        if self._session_factory is None:
            self._session_factory = create_session_factory(self._connect())
        return self._session_factory

    def _connect(self) -> Engine:
        if self._engine is None:
            try:
                self._engine = create_database_engine(self._settings)
            except ConfigurationFailure as error:
                raise _unavailable(error) from error
        return self._engine
