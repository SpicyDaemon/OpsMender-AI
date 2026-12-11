"""Columns for MCP server tokens and environment values encrypted at rest
(M1-205).

``mcp_servers.token`` and ``env_vars`` held these values as entered. The
server now writes them encrypted with its secret key into
``token_encrypted`` and ``env_vars_encrypted`` (the environment as one JSON
object) and leaves ``token`` and ``env_vars`` empty. The upgrade only adds
the two columns and needs no key: a value stored before it stays where it
is and is read as it is, and the server encrypts it, with the key it reads
with, when it starts (``backend/auth/stored_secrets.py``).

The downgrade opens every encrypted value with the key in force where it
runs (as the server reads it) and puts it back in ``token`` or
``env_vars``, where an older server reads it, then drops the two columns.
A value that key cannot open stops the downgrade before anything is
changed, naming the server: run it with the server's configuration, or
enter that value again first. A value already in ``token`` or ``env_vars``
is the newer and is kept.

Revision ID: 5a2e9c1d7b40
Revises: c7d8e9f0a1b2
"""

from __future__ import annotations

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "5a2e9c1d7b40"
down_revision: Union[str, Sequence[str], None] = "c7d8e9f0a1b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("mcp_servers") as batch_op:
        batch_op.add_column(sa.Column("token_encrypted", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("env_vars_encrypted", sa.Text(), nullable=True))


def downgrade() -> None:
    from backend.auth.secrets import decrypt_secret

    servers = sa.table(
        "mcp_servers",
        sa.column("id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("token", sa.Text()),
        sa.column("env_vars", sa.JSON(none_as_null=True)),
        sa.column("token_encrypted", sa.Text()),
        sa.column("env_vars_encrypted", sa.Text()),
    )

    def opened(row, stored: str, what: str) -> str:
        try:
            return decrypt_secret(stored)
        except (ValueError, RuntimeError) as exc:
            raise RuntimeError(
                f"Downgrade stopped, nothing was changed: the {what} of MCP "
                f"server {row.name} cannot be opened with the secret key in "
                "force here. Run it with the server's configuration, or enter "
                "that value again first."
            ) from exc

    bind = op.get_bind()
    restored = []
    for row in bind.execute(sa.select(servers)).all():
        values = {}
        if row.token is None and row.token_encrypted:
            values["token"] = opened(row, row.token_encrypted, "token")
        if row.env_vars is None and row.env_vars_encrypted:
            env = opened(row, row.env_vars_encrypted, "environment values")
            values["env_vars"] = json.loads(env)
        if values:
            restored.append((row.id, values))
    for row_id, values in restored:
        bind.execute(sa.update(servers).where(servers.c.id == row_id).values(**values))

    with op.batch_alter_table("mcp_servers") as batch_op:
        batch_op.drop_column("env_vars_encrypted")
        batch_op.drop_column("token_encrypted")
