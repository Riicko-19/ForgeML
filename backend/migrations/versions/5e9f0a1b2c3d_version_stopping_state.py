"""Allow the `stopping` deployment version state.

A version is marked `stopping` before its container is removed, so that nothing
can activate it in between. Only the check constraint changes; no row does.

Revision ID: 5e9f0a1b2c3d
Revises: 4d8e9f0a1b2c
Create Date: 2026-12-29

"""

from collections.abc import Sequence

from alembic import op

revision: str = "5e9f0a1b2c3d"
down_revision: str | None = "4d8e9f0a1b2c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_deployment_versions_state"
BEFORE = "'building', 'starting', 'ready', 'active', 'failed', 'stopped'"


def _replace_check(states: str) -> None:
    op.drop_constraint(op.f(NAME), "deployment_versions", type_="check")
    op.create_check_constraint(
        op.f(NAME), "deployment_versions", f"state IN ({states})"
    )


def upgrade() -> None:
    _replace_check(f"{BEFORE}, 'stopping'")


def downgrade() -> None:
    # An unfinished stop has no name in the older schema; `ready` can be stopped
    # again, and activating it re-checks its health.
    op.execute(
        "UPDATE deployment_versions SET state = 'ready' WHERE state = 'stopping'"
    )
    _replace_check(BEFORE)
