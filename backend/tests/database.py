"""Which database the tests may use: never the one the application uses.

The fixtures TRUNCATE tables, so pointing them at a development database deletes
its records. Everything here exists to make that impossible by default: tests get
their own database, and any other name is refused before anything is touched.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

DEFAULT_URL = "postgresql+psycopg://forgeml:forgeml@127.0.0.1:55432/forgeml_test"
REQUIRED_SUFFIX = "_test"

_ready: set[str] = set()


def database_url() -> str:
    """The test database's URL, created on first use if it does not exist."""

    url = os.environ.get("FORGEML_TEST_DATABASE_URL", DEFAULT_URL)
    if url not in _ready:
        _create_if_missing(url)
        _ready.add(url)
    return url


def _create_if_missing(url: str) -> None:
    parsed = make_url(url)
    name = parsed.database or ""
    if not name.endswith(REQUIRED_SUFFIX):
        raise RuntimeError(
            f"refusing to run tests against the database {name!r}: they erase its "
            f"tables. Use a database whose name ends in {REQUIRED_SUFFIX!r}."
        )
    engine = create_engine(
        parsed.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    try:
        with engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
            ).scalar()
            if not exists:
                quoted = engine.dialect.identifier_preparer.quote(name)
                connection.execute(text(f"CREATE DATABASE {quoted}"))
    finally:
        engine.dispose()
