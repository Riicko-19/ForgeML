"""epic 2 api key roles

Adds `api_keys.role` (ADR-027).

Additive and reversible. The column is NOT NULL with a server default of
`admin`, and **existing rows keep that default deliberately**: every key issued
before this migration genuinely does have full authority, so anything narrower
would silently break the deployments relying on them. The upgrade note tells
operators to re-issue narrower keys and revoke the originals -- a decision only
they can make.

Revision ID: 4d8e9f0a1b2c
Revises: 3c7d8e9f0a1b
Create Date: 2026-07-18

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4d8e9f0a1b2c"
down_revision: str | None = "3c7d8e9f0a1b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("admin", "deployer", "reader", "predictor")


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column(
            "role",
            sa.String(length=16),
            nullable=False,
            server_default="admin",
        ),
    )
    # The database refuses a role the domain does not define. A typo in a role
    # name must fail the write, not authenticate as something unintended.
    op.create_check_constraint(
        "role",
        "api_keys",
        sa.column("role").in_(ROLES),
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_api_keys_role"), "api_keys", type_="check")
    op.drop_column("api_keys", "role")
