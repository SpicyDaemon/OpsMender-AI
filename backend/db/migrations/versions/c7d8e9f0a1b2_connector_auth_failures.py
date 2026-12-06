"""Count a connector's real calls whose credential was rejected (M1-190).

A connector's health changed only when an admin pressed Test, so one whose
calls the provider refused with 401 kept reading healthy. The runtime now
counts such calls in a row, and a success sets the count back to zero;
after three in a row the connector reads error. Every existing row starts
at zero.

Revision ID: c7d8e9f0a1b2
Revises: b6c7d8e9f0a1
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c7d8e9f0a1b2"
down_revision: Union[str, Sequence[str], None] = "b6c7d8e9f0a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("integration_connectors") as batch_op:
        batch_op.add_column(
            sa.Column("auth_failures", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    with op.batch_alter_table("integration_connectors") as batch_op:
        batch_op.drop_column("auth_failures")
