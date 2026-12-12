"""At most one default model config per workspace (M1-220).

The writers kept one default per workspace, but a row written another way
(by hand in SQL) or two writers in parallel on PostgreSQL could leave two.
A partial unique index on ``model_configs (org_id) WHERE is_default`` now
refuses a second one.

The upgrade first keeps, in each workspace with more than one default, the
one the server already uses (``ModelConfigRepo.list_defaults``: an enabled
config first, then the earliest created, then the lowest id) and clears the
flag on the others, in one statement that reads only the rows marked
default; then it creates the index. ``org_id`` is not nullable, so every
row belongs to a workspace. On PostgreSQL the table is locked against
writes (reads go on) until the upgrade commits, so no writer can add a
second default between the repair and the index.

The downgrade drops the index. It does not mark default again a config
whose flag the upgrade cleared.

Revision ID: 89d04b399d90
Revises: 5a2e9c1d7b40
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "89d04b399d90"
down_revision: Union[str, Sequence[str], None] = "5a2e9c1d7b40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "uq_model_config_default"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("LOCK TABLE model_configs IN SHARE ROW EXCLUSIVE MODE")

    configs = sa.table(
        "model_configs",
        sa.column("id", sa.Uuid()),
        sa.column("org_id", sa.Uuid()),
        sa.column("is_default", sa.Boolean()),
        sa.column("is_active", sa.Boolean()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    kept = configs.alias("kept")
    in_use = (
        sa.select(kept.c.id)
        .where(kept.c.org_id == configs.c.org_id, kept.c.is_default)
        .order_by(kept.c.is_active.desc(), kept.c.created_at, kept.c.id)
        .limit(1)
        .scalar_subquery()
    )
    bind.execute(
        configs.update()
        .where(configs.c.is_default, configs.c.id != in_use)
        .values(is_default=False)
    )

    op.create_index(
        INDEX,
        "model_configs",
        ["org_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
        sqlite_where=sa.text("is_default"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="model_configs")
