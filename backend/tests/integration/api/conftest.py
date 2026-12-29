"""Shared database setup for the HTTP integration tests."""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config

from tests.database import database_url

TABLES = ("audit_events", "package_validations", "operations", "packages")


@pytest.fixture(scope="session")
def migrated() -> None:
    """Bring the schema to head once, via the migration the operator would run."""

    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url())
    command.upgrade(config, "head")
